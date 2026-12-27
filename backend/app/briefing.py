"""The morning briefing: what is due today, what slipped, what to sweep.

Everything the dashboard's "Upcoming" panel knows is only visible while a tab
is open, which makes it passive. This is the same information, pushed: one
message per user on weekday mornings, by mail, in Slack or both as the user
chose (#550). The worker sends it (app/jobs/briefing.py), one job per user and
channel, so a failed delivery is a failed job on the System page.
`scripts/send_briefing.py` renders or posts the Slack message by hand.

Both renderings are built from the same lines (`briefing_sections`). Slack
caps a section; the mail does not.

"Today" is a calendar day in the operator's timezone (BRIEFING_TIMEZONE), not
UTC. The task form files a due date as 23:59 local, which is 21:59Z in summer
— a UTC window would still call that today, but a task filed at 00:30 local
would slip a day, and a meeting at 23:30 local would land in tomorrow's
briefing. All comparisons happen on aware timestamps against a window
computed once per run.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from markupsafe import Markup
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.archive import live
from app.auth.users import User
from app.db import count_rows
from app.keep_in_touch import DueContact, due_contacts, load_due
from app.mail import Mail, render_mail

# The package, not the three modules this file names: a mapper is configured
# against the whole registry, so importing only Task/Interaction/Watch leaves
# `Interaction.projects` unable to resolve "Project" and the first query
# fails. See app/models/__init__.py — the API is only safe here because it
# imports every router.
from app.models import Capture, Deal, Interaction, Task, Watch
from app.models.deal import IN_PLAY_STAGES, OPEN_STAGES, overdue_on, revisit_due_on
from app.models.next_step import next_step_exists
from app.models.sequence import SequenceEnrollment, SequenceEnrollmentStep
from app.retention import pending_count

logger = logging.getLogger(__name__)

# Lines per section before "…and n more". Slack caps a section block at 3000
# characters, and a briefing that scrolls is one nobody reads anyway.
MAX_LINES = 15

# How far ahead a tender's submission deadline is listed (#129). Two weeks is
# about the least a bid can be written in, so a deadline further out is not yet
# news, and one inside it is something to plan the next days around.
TENDER_HORIZON_DAYS = 14
# Rows of keep-in-touch contacts the briefing carries; the total is counted apart.
KEEP_IN_TOUCH_LISTED = 50

# How long to wait for Slack before giving up. The job is retried, so this only
# has to be long enough for a slow response, not an outage.
SLACK_TIMEOUT_SECONDS = 15

# Called with the webhook URL and the message payload; must raise on failure.
# Injected so a dry run can print instead, and so tests never touch the network.
Poster = Callable[[str, dict[str, Any]], None]


class SlackDeliveryError(RuntimeError):
    """Slack did not accept the message. The text never carries the webhook
    URL — it is a bearer credential, and this ends up in the job's log.

    Raised as one of the two below, which say whether trying again can help,
    as `TransientMailError` and `PermanentMailError` do for mail.

    `summary` is what may be kept in the database (app/integrations.py) when the
    text quotes a reply.
    """

    def __init__(self, message: str, *, summary: str | None = None) -> None:
        super().__init__(message)
        self.summary = summary


class TransientSlackError(SlackDeliveryError):
    """Slack could not be reached or was not able to answer: a network error, a
    timeout, a 5xx, a rate limit. The same message may well go through later."""


class PermanentSlackError(SlackDeliveryError):
    """Slack understood the message and refused it — a revoked webhook, a
    payload it rejects — or there is no webhook. Sending it again gets the same
    answer."""


@dataclass(frozen=True)
class DayWindow:
    """One calendar day in the operator's timezone, as aware bounds.

    `start` is local midnight, `end` the next one. Half-open, so 23:59 local
    is today and 00:00 tomorrow is not. The bounds carry their own offset, so
    comparing them against a timestamptz column is an instant comparison —
    the database never sees a naive value.
    """

    today: date
    start: datetime
    end: datetime
    tz: ZoneInfo

    @classmethod
    def containing(cls, now: datetime, tz: ZoneInfo) -> DayWindow:
        today = now.astimezone(tz).date()
        # combine() with a ZoneInfo resolves the offset per wall-clock time,
        # so a window that spans a DST switch is 23 or 25 hours long, as it
        # should be, rather than a fixed 24.
        start = datetime.combine(today, time.min, tzinfo=tz)
        end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)
        return cls(today=today, start=start, end=end, tz=tz)

    def local(self, moment: datetime) -> datetime:
        return moment.astimezone(self.tz)

    def days_late(self, moment: datetime) -> int:
        """Whole calendar days before today; 0 when it is today or later.

        Calendar days, not 24-hour periods: something due yesterday at 23:59
        is one day late at 07:00 this morning, not zero.
        """
        return max(0, (self.today - self.local(moment).date()).days)

    def days_until(self, moment: datetime) -> int:
        """Whole calendar days from today to `moment`'s local day; 0 for today."""
        return (self.local(moment).date() - self.today).days

    def days_past(self, day: date) -> int:
        """`days_late` for a value that is already a calendar date, such as a
        deal's expected close: no timezone to apply, the date is the date."""
        return max(0, (self.today - day).days)


@dataclass(frozen=True)
class RepliedSequence:
    """A sequence that ended because the other side answered (#548)."""

    deal: Deal
    template_name: str
    ended_at: datetime


@dataclass
class Briefing:
    """One user's day, in the order it is worked."""

    user: User
    window: DayWindow
    # Open, due before today. Most overdue first.
    overdue_tasks: list[Task] = field(default_factory=list)
    # Open, due today. High priority first.
    tasks_today: list[Task] = field(default_factory=list)
    # Planned for today and not yet marked as happened — any kind, because a
    # planned email is a commitment too.
    interactions_today: list[Interaction] = field(default_factory=list)
    # Planned before today and never confirmed. The form marks anything logged
    # in the past as done, so these are the ones that were scheduled and then
    # neither happened nor got cancelled — the log is lying until they are.
    unconfirmed_interactions: list[Interaction] = field(default_factory=list)
    # Active sources due today or overdue. "Due today" rather than "due now"
    # (the API's `?due=true`): a source due at 15:00 belongs in the 07:00
    # briefing, not in tomorrow's as overdue.
    watches_due: list[Watch] = field(default_factory=list)
    # Captures still waiting to be worked, oldest first. No date filter, unlike
    # everything above: a capture has no due date, which is exactly why it
    # needs to be here. Nothing else in the app would ever surface one, so an
    # inbox nobody opens is invisible until the names in it are cold.
    captures_waiting: list[Capture] = field(default_factory=list)
    # Open deals with no open task and nothing planned from today on, longest
    # in their stage first. The same blind spot as a capture: no date of its
    # own, so nothing else would ever bring it up again.
    stalled_deals: list[Deal] = field(default_factory=list)
    # In play, with an expected close date before today, furthest past first
    # (#117). A forecast that has expired reads exactly like one that has not
    # until something says so. A deal can be here and stalled at once: the two
    # sections ask different questions of it.
    overdue_deals: list[Deal] = field(default_factory=list)
    # Open tenders with a submission deadline from the start of today up to
    # TENDER_HORIZON_DAYS ahead, soonest first (#129). Not those judged a no-go.
    # Past deadlines are left out on purpose: after the deadline the question is
    # won or lost, which is the stage's job, not a date's.
    tender_deadlines: list[Deal] = field(default_factory=list)
    # Lost, with a revisit date today or earlier, oldest date first (#118).
    # The "not this quarter" that was given a date: nothing else would ever
    # bring a lost deal back up.
    revisit_deals: list[Deal] = field(default_factory=list)
    # Contacts nobody has been in touch with for as long as their interval, or
    # worth waking up after a finished project, longest quiet first (#551). One
    # whose only reason is a lost deal is left out: "Lost deals to revisit"
    # above already has that deal.
    keep_in_touch: list[DueContact] = field(default_factory=list)
    # How many are due in all: `keep_in_touch` holds only the first
    # KEEP_IN_TOUCH_LISTED, because the first bulk interval can make hundreds
    # of old contacts due at once.
    keep_in_touch_total: int = 0

    @property
    def keep_in_touch_count(self) -> int:
        return max(self.keep_in_touch_total, len(self.keep_in_touch))

    # Sequences that ended as `replied` since the previous weekday, newest
    # first: the answer has to be read and answered by a person (#548).
    sequences_replied: list[RepliedSequence] = field(default_factory=list)
    # Entries on the Data retention page waiting to be approved (#596). Nothing
    # is deleted until somebody looks, so this is the reminder to look.
    retention_pending: int = 0
    # Task id → (step, of how many) for the overdue and due-today tasks that are
    # a sequence's current step.
    sequence_steps: dict[UUID, tuple[int, int]] = field(default_factory=dict)

    @property
    def sequence_steps_due(self) -> int:
        """How many of the overdue and due-today tasks are sequence steps."""
        return sum(
            1 for t in (*self.overdue_tasks, *self.tasks_today) if t.id in self.sequence_steps
        )

    @property
    def recipient(self) -> str:
        return self.user.name or self.user.email

    @property
    def is_empty(self) -> bool:
        return not (
            self.overdue_tasks
            or self.tasks_today
            or self.interactions_today
            or self.unconfirmed_interactions
            or self.watches_due
            or self.captures_waiting
            or self.stalled_deals
            or self.overdue_deals
            or self.tender_deadlines
            or self.revisit_deals
            or self.keep_in_touch
            or self.sequences_replied
            or self.retention_pending
        )


@dataclass(frozen=True)
class BriefingQueries:
    """The briefing's selects, unexecuted.

    Separate from `gather_briefing` so the dashboard (app/metrics.py) can count
    the same rows instead of keeping a second definition of "overdue" or
    "unconfirmed" — two definitions drift, and then the dashboard and the 07:00
    message disagree about what is late (DASHBOARD.md, rule 4).
    """

    overdue_tasks: Select[tuple[Task]]
    tasks_today: Select[tuple[Task]]
    interactions_today: Select[tuple[Interaction]]
    unconfirmed_interactions: Select[tuple[Interaction]]
    watches_due: Select[tuple[Watch]]
    captures_waiting: Select[tuple[Capture]]
    stalled_deals: Select[tuple[Deal]]
    overdue_deals: Select[tuple[Deal]]
    tender_deadlines: Select[tuple[Deal]]
    revisit_deals: Select[tuple[Deal]]


def briefing_queries(user_id: UUID, window: DayWindow) -> BriefingQueries:
    """Everything that wants `user_id`'s attention on `window`'s day, as queries."""
    # Nothing archived is ever in the briefing: it was put away so that it
    # would stop asking for attention.
    open_tasks = select(Task).where(Task.user_id == user_id, Task.done.is_(False), live(Task))
    planned = select(Interaction).where(
        Interaction.user_id == user_id, Interaction.done.is_(False), live(Interaction)
    )
    return BriefingQueries(
        overdue_tasks=open_tasks.where(Task.due_date < window.start).order_by(
            Task.due_date.asc(), Task.priority.desc(), Task.id.asc()
        ),
        tasks_today=open_tasks.where(
            Task.due_date >= window.start, Task.due_date < window.end
        ).order_by(Task.priority.desc(), Task.due_date.asc(), Task.id.asc()),
        interactions_today=planned.where(
            Interaction.occurred_at >= window.start, Interaction.occurred_at < window.end
        ).order_by(Interaction.occurred_at.asc(), Interaction.id.asc()),
        unconfirmed_interactions=planned.where(Interaction.occurred_at < window.start).order_by(
            Interaction.occurred_at.asc(), Interaction.id.asc()
        ),
        watches_due=select(Watch)
        .where(
            Watch.user_id == user_id,
            Watch.active.is_(True),
            Watch.next_due_at < window.end,
            live(Watch),
        )
        .order_by(Watch.next_due_at.asc(), Watch.id.asc()),
        captures_waiting=select(Capture)
        .where(Capture.user_id == user_id, Capture.status == "new", live(Capture))
        .order_by(Capture.created_at.asc(), Capture.id.asc()),
        # Planned from the start of today, not from this instant: a meeting
        # earlier today that is still unconfirmed is in the calendar section
        # above, so the deal it is about has not been forgotten. And the
        # briefing's clock is the window's, not the database's `now()` that
        # `Deal.has_next_step` reads.
        stalled_deals=select(Deal)
        .where(
            Deal.user_id == user_id,
            Deal.stage.in_(IN_PLAY_STAGES),
            ~next_step_exists(window.start),
            live(Deal),
        )
        .order_by(Deal.stage_changed_at.asc(), Deal.id.asc()),
        # The window's calendar day, not `window.start`: an expected close is a
        # date with no time on it, and `overdue_on` is the one definition the
        # `?overdue=true` list shares.
        overdue_deals=select(Deal)
        .where(Deal.user_id == user_id, overdue_on(window.today), live(Deal))
        .order_by(Deal.expected_close_date.asc(), Deal.id.asc()),
        # OPEN_STAGES, drafts included: a tender still being written is exactly
        # the one whose deadline matters. `is_distinct_from` so a tender with no
        # verdict yet is listed — only an explicit "no" drops it.
        tender_deadlines=select(Deal)
        .where(
            Deal.user_id == user_id,
            Deal.deal_kind == "tender",
            Deal.stage.in_(OPEN_STAGES),
            Deal.fit.is_distinct_from("no"),
            Deal.submission_deadline >= window.start,
            Deal.submission_deadline < window.start + timedelta(days=TENDER_HORIZON_DAYS),
            live(Deal),
        )
        .order_by(Deal.submission_deadline.asc(), Deal.id.asc()),
        # A calendar day again, like the expected close: `revisit_due_on` is
        # the one definition the dashboard will share.
        revisit_deals=select(Deal)
        .where(Deal.user_id == user_id, revisit_due_on(window.today), live(Deal))
        .order_by(Deal.revisit_at.asc(), Deal.id.asc()),
    )


def previous_weekday_start(window: DayWindow) -> datetime:
    """Local midnight of the weekday before `window`'s day: Monday looks back to Friday."""
    day = window.today - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return datetime.combine(day, time.min, tzinfo=window.tz)


async def _sequence_steps(session: AsyncSession, tasks: list[Task]) -> dict[UUID, tuple[int, int]]:
    """For each task that is a sequence's current step: which step of how many."""
    ids = [t.id for t in tasks]
    if not ids:
        return {}
    siblings = aliased(SequenceEnrollmentStep)
    total = (
        select(func.count())
        .where(siblings.enrollment_id == SequenceEnrollmentStep.enrollment_id)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(SequenceEnrollmentStep.task_id, SequenceEnrollmentStep.position, total).where(
            SequenceEnrollmentStep.task_id.in_(ids), SequenceEnrollmentStep.status == "open"
        )
    )
    return {task_id: (position, count) for task_id, position, count in rows.tuples()}


async def _sequences_replied(
    session: AsyncSession, user: User, window: DayWindow
) -> list[RepliedSequence]:
    rows = await session.execute(
        select(SequenceEnrollment, Deal)
        .join(Deal, Deal.id == SequenceEnrollment.deal_id)
        .where(
            SequenceEnrollment.user_id == user.id,
            SequenceEnrollment.status == "replied",
            SequenceEnrollment.ended_at >= previous_weekday_start(window),
            SequenceEnrollment.ended_at < window.end,
            live(Deal),
        )
        .order_by(SequenceEnrollment.ended_at.desc(), SequenceEnrollment.id.asc())
    )
    return [
        RepliedSequence(deal=deal, template_name=e.template_name, ended_at=e.ended_at)
        for e, deal in rows.tuples()
        if e.ended_at is not None
    ]


async def gather_briefing(session: AsyncSession, user: User, window: DayWindow) -> Briefing:
    """Everything that wants `user`'s attention today."""
    queries = briefing_queries(user.id, window)
    overdue_tasks = list(await session.scalars(queries.overdue_tasks))
    tasks_today = list(await session.scalars(queries.tasks_today))
    return Briefing(
        user=user,
        window=window,
        overdue_tasks=overdue_tasks,
        tasks_today=tasks_today,
        sequence_steps=await _sequence_steps(session, [*overdue_tasks, *tasks_today]),
        sequences_replied=await _sequences_replied(session, user, window),
        # "Due" is judged at the start of the day: two years leave no hurry
        # measured in hours.
        retention_pending=await pending_count(session, user.id, window.start),
        interactions_today=list(await session.scalars(queries.interactions_today)),
        unconfirmed_interactions=list(await session.scalars(queries.unconfirmed_interactions)),
        watches_due=list(await session.scalars(queries.watches_due)),
        captures_waiting=list(await session.scalars(queries.captures_waiting)),
        stalled_deals=list(await session.scalars(queries.stalled_deals)),
        overdue_deals=list(await session.scalars(queries.overdue_deals)),
        tender_deadlines=list(await session.scalars(queries.tender_deadlines)),
        revisit_deals=list(await session.scalars(queries.revisit_deals)),
        keep_in_touch=await load_due(
            session, user.id, window, limit=KEEP_IN_TOUCH_LISTED, skip_revisit_only=True
        ),
        keep_in_touch_total=await count_rows(
            session, due_contacts(user.id, window, skip_revisit_only=True)
        ),
    )


# --- Rendering ---------------------------------------------------------------
#
# One briefing, two renderings. The lines are built once, as spans with a style
# and an optional link, so Slack and the mail say the same things in the same
# order and cannot drift apart; `render_slack` and `briefing_mail` only decide
# how a span is written and how many lines fit.

Style = Literal["plain", "strong", "em"]


@dataclass(frozen=True)
class Span:
    """A run of text in a line: plain, bold or italic, and perhaps a link."""

    text: str
    style: Style = "plain"
    url: str | None = None


# One bullet, without the bullet: a list of spans, separators included.
Line = list[Span]


@dataclass(frozen=True)
class Section:
    title: str
    lines: list[Line]
    # How many there are in all, when `lines` holds only the first of them, and
    # the app's page that lists the rest.
    total: int | None = None
    rest_path: str = ""
    # The lines sum up `total` rather than listing the first of them, so there
    # is no "…and n more".
    summed_up: bool = False

    @property
    def count(self) -> int:
        return max(self.total or 0, len(self.lines))

    @property
    def listed(self) -> int:
        """How many of `count` the lines account for."""
        return self.count if self.summed_up else len(self.lines)


def _plain(text: str) -> list[Span]:
    return [Span(text)]


def _strong(text: str) -> list[Span]:
    return [Span(text, "strong")]


def _em(text: str) -> list[Span]:
    return [Span(text, "em")]


def _anchor(url: str, label: str) -> list[Span]:
    return [Span(label, url=url)]


def _join(parts: list[list[Span]]) -> Line:
    """The parts of a line, with the " · " between them."""
    line: Line = []
    for part in parts:
        if line:
            line.append(Span(" · "))
        line.extend(part)
    return line


def escape(text: str) -> str:
    """Slack's mrkdwn reads &, < and > as control characters — a task called
    "<urgent> A & B" would otherwise render as a broken link."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _link(url: str, label: str) -> str:
    # The two characters that would end the URL part of <url|label> early.
    safe_url = url.replace("|", "%7C").replace(">", "%3E")
    return f"<{safe_url}|{escape(label)}>"


def _mrkdwn(line: Line) -> str:
    """A line as Slack mrkdwn."""
    out: list[str] = []
    for span in line:
        if span.url is not None:
            out.append(_link(span.url, span.text))
        elif span.style == "strong":
            out.append(f"*{escape(span.text)}*")
        elif span.style == "em":
            out.append(f"_{escape(span.text)}_")
        else:
            out.append(escape(span.text))
    return "".join(out)


def _is_web_url(url: str) -> bool:
    try:
        return urlsplit(url).scheme.lower() in ("http", "https")
    except ValueError:  # "http://[abc": user input, shown as plain text
        return False


def _plain_text(line: Line) -> str:
    """A line for the text part of a mail: no markup, a link's address after
    its label so it can still be followed."""
    out: list[str] = []
    for span in line:
        if span.url is not None and _is_web_url(span.url):
            out.append(f"{span.text} ({span.url})")
        else:
            out.append(span.text)
    return "".join(out)


def _html(line: Line) -> Markup:
    """A line as HTML. Only http and https addresses become links: a capture's
    or a watch's URL is whatever was typed in, and `javascript:` is a URL too."""
    out: list[Markup] = []
    for span in line:
        text = Markup.escape(span.text)
        if span.url is not None and _is_web_url(span.url):
            text = Markup('<a href="{}" style="color:#1c1917;">{}</a>').format(span.url, text)
        elif span.style == "strong":
            text = Markup("<strong>{}</strong>").format(text)
        elif span.style == "em":
            text = Markup("<em>{}</em>").format(text)
        out.append(text)
    return Markup("").join(out)


def _late(days: int) -> list[Span]:
    return _em("1 day overdue" if days == 1 else f"{days} days overdue")


def _task_line(
    task: Task, window: DayWindow, steps: dict[UUID, tuple[int, int]] | None = None
) -> Line:
    parts = [_strong(task.title)]
    about = " · ".join(p for p in (task.contact_name, task.deal_title) if p)
    if about:
        parts.append(_plain(about))
    if steps is not None and task.id in steps:
        position, count = steps[task.id]
        parts.append(_plain(f"step {position} of {count}"))
    if task.due_date is not None and (late := window.days_late(task.due_date)):
        parts.append(_late(late))
    if task.recurrence_rule is not None:
        parts.append(_plain("repeats"))
    # Red is the overdue colour in the app (T41); here the mark is a symbol so
    # an overdue low-priority task still reads differently from an urgent one.
    prefix = _plain("❗ ") if task.priority >= 2 else []
    return [*prefix, *_join(parts)]


def _interaction_line(interaction: Interaction, window: DayWindow, *, with_date: bool) -> Line:
    local = window.local(interaction.occurred_at)
    when = f"{local:%a} {local.day} {local:%b}" if with_date else f"{local:%H:%M}"
    parts = [_plain(when), _strong(interaction.subject), _plain(interaction.kind)]
    who = [c.name for c in interaction.contacts] or [o.name for o in interaction.organizations]
    if who:
        parts.append(_plain("with " + ", ".join(who)))
    if interaction.duration_minutes:
        parts.append(_plain(f"{interaction.duration_minutes} min"))
    return _join(parts)


def _watch_line(watch: Watch, window: DayWindow) -> Line:
    parts = [_anchor(watch.url, watch.name)]
    if watch.organization_name:
        parts.append(_plain(watch.organization_name))
    if watch.last_checked_at is None:
        parts.append(_plain("never swept"))
    elif late := window.days_late(watch.next_due_at):
        parts.append(_late(late))
    else:
        parts.append(_plain("due today"))
    return _join(parts)


def _capture_line(capture: Capture, window: DayWindow) -> Line:
    """One waiting capture: who, the link, and how long it has sat there.

    The age is the part that matters. "3 waiting" is a healthy inbox on a
    Tuesday and a broken habit if the oldest is from March, and a name captured
    six weeks ago is a name the person no longer remembers giving.
    """
    label = capture.display_name
    parts = [_anchor(capture.url, label) if capture.url else _strong(label)]
    if capture.note:
        parts.append(_plain(capture.note))
    # Days since it was captured. `days_late` measures calendar days before
    # today, which is the same question asked of a creation date.
    if waiting := window.days_late(capture.created_at):
        parts.append(_em("waiting 1 day" if waiting == 1 else f"waiting {waiting} days"))
    return _join(parts)


def _stalled_deal_line(deal: Deal, window: DayWindow) -> Line:
    """One deal nobody is working: what, with whom, and how long it has sat.

    Built like `_capture_line`, and for the same reason the age is the point:
    a deal two days into `lead` is a deal just entered, one six weeks into
    `proposal` is one the other side has stopped thinking about.
    """
    parts = [_strong(deal.title)]
    who = " · ".join(p for p in (deal.contact_name, deal.organization_name) if p)
    if who:
        parts.append(_plain(who))
    # Calendar days since it entered its current stage — the same question
    # `days_late` answers for a due date.
    days = window.days_late(deal.stage_changed_at)
    if days == 0:
        parts.append(_em(f"in {deal.stage} since today"))
    else:
        parts.append(_em(f"{_count(days, 'day')} in {deal.stage}"))
    return _join(parts)


def _overdue_deal_line(deal: Deal, window: DayWindow) -> Line:
    """One deal whose forecast has expired: what, with whom, and by how much.

    The stage is on the line because it decides what to do about it: a `lead`
    a month past its date wants a new date, a `negotiation` wants a phone call.
    """
    parts = [_strong(deal.title)]
    who = " · ".join(p for p in (deal.contact_name, deal.organization_name) if p)
    if who:
        parts.append(_plain(who))
    parts.append(_plain(deal.stage))
    # Never None here — the query only matches a date before today.
    if deal.expected_close_date is not None:
        days = window.days_past(deal.expected_close_date)
        parts.append(_em(f"{_count(days, 'day')} past expected close"))
    return _join(parts)


_FIT_LABELS = {"solo": "bid solo", "consortium_only": "consortium only", "no": "no bid"}


def _tender_deadline_line(deal: Deal, window: DayWindow) -> Line:
    """One tender about to close: what, for whom, and exactly when.

    The time is on the line because portals close at 10:00 or 12:00, not at
    midnight — "due Thursday" read at 11:00 on Thursday is already too late.
    """
    parts = [_strong(deal.title)]
    if deal.organization_name:
        parts.append(_plain(deal.organization_name))
    # Never None here — the query only matches a deadline inside the horizon.
    if deal.submission_deadline is not None:
        local = window.local(deal.submission_deadline)
        parts.append(_plain(f"{local:%a} {local.day:02d} {local:%b %H:%M}"))
        days = window.days_until(deal.submission_deadline)
        parts.append(_em("today" if days == 0 else f"in {_count(days, 'day')}"))
    if deal.fit is not None:
        parts.append(_plain(_FIT_LABELS[deal.fit]))
    return _join(parts)


# How a lost category reads in a sentence. Kept with the line that uses it;
# the client has its own labels for its own UI.
LOST_CATEGORY_LABELS = {
    "price": "price",
    "timing": "timing",
    "scope": "scope",
    "competitor": "competitor",
    "no_response": "no response",
    "other": "other",
}


def _revisit_deal_line(deal: Deal, window: DayWindow) -> Line:
    """One lost deal due for a second look: what, with whom, why it was lost
    and since when it has been due. The category is on the line because it
    decides what the second look is: "timing" wants a call, "price" a new offer.
    """
    parts = [_strong(deal.title)]
    who = " · ".join(p for p in (deal.contact_name, deal.organization_name) if p)
    if who:
        parts.append(_plain(who))
    if deal.lost_category is not None:
        label = LOST_CATEGORY_LABELS.get(deal.lost_category, deal.lost_category)
        parts.append(_plain(f"lost on {label}"))
    # Never None here — the query only matches a date up to today.
    if deal.revisit_at is not None:
        days = window.days_past(deal.revisit_at)
        if days == 0:
            parts.append(_em("due for a second look today"))
        else:
            parts.append(_em(f"due for a second look for {_count(days, 'day')}"))
    return _join(parts)


_REASON_TEXT = {
    "interval": "due to hear from you",
    "revisit_deal": "lost deal to revisit",
    "completed_project": "project finished, gone quiet",
}


def _keep_in_touch_line(due: DueContact) -> Line:
    """One contact due to hear from me: who, how long, and why now.

    The last topic is on the line because "write to Maria" is easier with
    "last: the framework contract" next to it.
    """
    contact = due.contact
    parts = [_strong(contact.name)]
    if contact.organization_name:
        parts.append(_plain(contact.organization_name))
    parts.append(_em(f"{_count(due.days_quiet, 'day')} quiet"))
    parts.append(_plain(", ".join(_REASON_TEXT[r] for r in due.reasons)))
    if due.last_interaction is not None:
        parts.append(_plain(f"last: {due.last_interaction.subject}"))
    if due.project is not None:
        parts.append(_plain(f"project {due.project.name}"))
    return _join(parts)


def _replied_sequence_line(replied: RepliedSequence, window: DayWindow) -> Line:
    """One sequence the other side answered: the deal, whom, and which sequence."""
    deal = replied.deal
    parts = [_strong(deal.title)]
    who = " · ".join(p for p in (deal.contact_name, deal.organization_name) if p)
    if who:
        parts.append(_plain(who))
    parts.append(_plain(replied.template_name))
    local = window.local(replied.ended_at)
    parts.append(_em(f"replied {local:%a} {local.day} {local:%b}"))
    return _join(parts)


def _capped(lines: list[str], total: int) -> list[str]:
    shown = lines[:MAX_LINES]
    hidden = total - len(shown)
    return [*shown, f"…and {hidden} more"] if hidden else shown


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


# Said when there is nothing to show; the same words in Slack and in the mail.
CLEAR_DAY = (
    "Nothing due, nothing overdue, nothing to sweep, "
    "nobody waiting to be written to, no deal left "
    "without a next step or past its close date, "
    "no tender deadline coming up, no lost deal to revisit, "
    "nobody to keep in touch with, no sequence stopped by a reply. "
    "Clear day."
)


def _retention_line(pending: int, app_url: str | None) -> Line:
    entries = "1 entry" if pending == 1 else f"{pending} entries"
    parts = [_plain(f"{entries} marked for deletion, waiting for your approval")]
    if app_url:
        parts.append(_anchor(f"{app_url.rstrip('/')}/retention", "Review on Data retention"))
    return _join(parts)


def briefing_sections(briefing: Briefing, app_url: str | None = None) -> list[Section]:
    """The sections that have something in them, in the order they are worked.

    The one list both channels render from. Every line is here; the cap is
    Slack's alone.
    """
    window = briefing.window
    # Tender deadlines first: a missed one cannot be made up with a phone call.
    sections = [
        Section(
            "Tender deadlines",
            [_tender_deadline_line(d, window) for d in briefing.tender_deadlines],
        ),
        Section(
            "Replied, sequence stopped",
            [_replied_sequence_line(r, window) for r in briefing.sequences_replied],
        ),
        Section(
            "Overdue",
            [_task_line(t, window, briefing.sequence_steps) for t in briefing.overdue_tasks],
        ),
        Section(
            "Due today",
            [_task_line(t, window, briefing.sequence_steps) for t in briefing.tasks_today],
        ),
        Section(
            "On the calendar today",
            [_interaction_line(i, window, with_date=False) for i in briefing.interactions_today],
        ),
        Section(
            "Planned, never confirmed",
            [
                _interaction_line(i, window, with_date=True)
                for i in briefing.unconfirmed_interactions
            ],
        ),
        Section("Sources to sweep", [_watch_line(w, window) for w in briefing.watches_due]),
        Section(
            "People to write to",
            [_capture_line(c, window) for c in briefing.captures_waiting],
        ),
        Section(
            "Deals with no next step",
            [_stalled_deal_line(d, window) for d in briefing.stalled_deals],
        ),
        Section(
            "Deals past expected close",
            [_overdue_deal_line(d, window) for d in briefing.overdue_deals],
        ),
        Section(
            "Lost deals to revisit",
            [_revisit_deal_line(d, window) for d in briefing.revisit_deals],
        ),
        Section(
            "Keep in touch",
            [_keep_in_touch_line(d) for d in briefing.keep_in_touch],
            total=briefing.keep_in_touch_count,
            rest_path="/keep-in-touch",
        ),
        # Last: it has no deadline of its own, only a promise that runs on.
        Section(
            "Data retention",
            [_retention_line(briefing.retention_pending, app_url)]
            if briefing.retention_pending
            else [],
            total=briefing.retention_pending,
            rest_path="/retention",
            summed_up=True,
        ),
    ]
    return [section for section in sections if section.lines]


def briefing_heading(briefing: Briefing) -> str:
    window = briefing.window
    return f"{window.today:%A}, {window.today.day} {window.today:%B %Y}"


def briefing_summary(briefing: Briefing) -> str:
    """One line with the numbers: Slack's notification preview, the mail's subject."""
    window = briefing.window
    if briefing.is_empty:
        summary = "nothing due"
    else:
        counts = [
            (len(briefing.tender_deadlines), "tender deadlines"),
            (len(briefing.overdue_tasks), "overdue"),
            (len(briefing.tasks_today), "due today"),
            (briefing.sequence_steps_due, "sequence steps due"),
            (len(briefing.sequences_replied), "replied"),
            (len(briefing.interactions_today), "on the calendar"),
            (len(briefing.unconfirmed_interactions), "unconfirmed"),
            (len(briefing.watches_due), "to sweep"),
            (len(briefing.captures_waiting), "to write"),
            (len(briefing.stalled_deals), "with no next step"),
            (len(briefing.overdue_deals), "past expected close"),
            (len(briefing.revisit_deals), "to revisit"),
            (briefing.keep_in_touch_count, "to keep in touch"),
            (briefing.retention_pending, "marked for deletion"),
        ]
        summary = " · ".join(f"{n} {label}" for n, label in counts if n)
    return f"{window.today:%a} {window.today.day} {window.today:%b}: {summary}"


def _section_block(section: Section) -> dict[str, Any]:
    body = "\n".join(
        _capped(
            ["• " + _mrkdwn(line) for line in section.lines],
            len(section.lines) if section.summed_up else section.count,
        )
    )
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"*{section.title}* ({section.count})\n{body}"},
    }


def render_slack(briefing: Briefing, *, app_url: str | None = None) -> dict[str, Any]:
    """The message as a Slack incoming-webhook payload.

    `text` is the notification preview and the fallback for clients that do
    not render blocks, so it has to say the numbers on its own.
    """
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": briefing_heading(briefing)}},
    ]
    if briefing.is_empty:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": CLEAR_DAY}})
    else:
        blocks.extend(_section_block(s) for s in briefing_sections(briefing, app_url))

    footer = [f"for {escape(briefing.recipient)}"]
    if app_url:
        footer.append(_link(app_url, "Open tinyCRM"))
    blocks.append(
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": " · ".join(footer)}],
        }
    )
    return {"text": briefing_summary(briefing), "blocks": blocks}


def account_notifications_url(app_url: str) -> str:
    """Where a recipient changes or stops these mails."""
    return f"{app_url.rstrip('/')}/account#notifications"


def briefing_mail(briefing: Briefing, app_url: str) -> Mail:
    """The briefing as a mail: the same sections, order and wording as Slack,
    and every line it was given — a mail is read once, at a desk, so nothing is
    cut here. A section loaded only in part says how many more there are."""
    sections = [
        {
            "title": s.title,
            "count": s.count,
            "lines": [{"text": _plain_text(line), "html": _html(line)} for line in s.lines],
            "more": s.count - s.listed,
            "rest_url": app_url.rstrip("/") + s.rest_path,
        }
        for s in briefing_sections(briefing, app_url)
    ]
    return render_mail(
        "briefing",
        briefing.user.email,
        briefing.user.name,
        {
            "name": briefing.user.name,
            "heading": briefing_heading(briefing),
            "summary": briefing_summary(briefing),
            "sections": sections,
            "clear_day": CLEAR_DAY if briefing.is_empty else None,
            "app_url": app_url.rstrip("/"),
            "settings_url": account_notifications_url(app_url),
        },
    )


# --- Delivery ----------------------------------------------------------------


def post_to_slack(webhook_url: str, payload: dict[str, Any]) -> None:
    """POST one message to an incoming webhook.

    Slack answers a bare "ok" on success and a short error code with a 4xx
    otherwise. Anything else is a failure, including a 200 that does not say
    "ok" — a captive portal or a misconfigured proxy would produce exactly
    that, and the run must not report a delivery that never happened.

    Raises one of the two errors that say whether trying again can help. No
    message ever holds the webhook URL, and no exception is chained: urllib's
    own text can carry the address.
    """
    try:
        request = urllib.request.Request(
            webhook_url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    except ValueError:
        raise PermanentSlackError("SLACK_WEBHOOK_URL is not a valid URL") from None
    try:
        with urllib.request.urlopen(request, timeout=SLACK_TIMEOUT_SECONDS) as response:
            reply = response.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace").strip()
        # A 5xx is Slack's trouble and a 429 its rate limit; both pass. Any
        # other answer is about this webhook and will not change.
        transient = exc.code == 429 or exc.code >= 500
        error = TransientSlackError if transient else PermanentSlackError
        raise error(
            f"Slack refused the message: HTTP {exc.code} {detail}",
            summary=f"Slack refused the message: HTTP {exc.code}",
        ) from None
    except urllib.error.URLError as exc:
        if not isinstance(exc.reason, OSError):
            # "unknown url type", no host: the webhook itself is wrong.
            raise PermanentSlackError(
                f"SLACK_WEBHOOK_URL is not usable: {exc.reason}",
                summary="SLACK_WEBHOOK_URL is not usable",
            ) from None
        raise TransientSlackError(
            f"could not reach Slack: {exc.reason}",
            summary=f"could not reach Slack: {type(exc.reason).__name__}",
        ) from None
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        # A slow read raises outside URLError.
        raise TransientSlackError(f"could not reach Slack: {type(exc).__name__}") from None
    if reply.strip() != "ok":
        raise PermanentSlackError(
            f"unexpected reply from Slack: {reply!r}", summary="unexpected reply from Slack"
        )


def wants_slack(user: User) -> bool:
    """Whether the account asked for the briefing in Slack."""
    return user.briefing_enabled and user.briefing_channel in ("slack", "both")


async def send_briefings(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    webhook_url: str,
    tz: ZoneInfo,
    now: datetime | None = None,
    app_url: str | None = None,
    post: Poster = post_to_slack,
    subscribed_only: bool = True,
) -> list[Briefing]:
    """Gather and deliver one Slack briefing per active user.

    Only for `scripts/send_briefing.py`; the worker sends through
    app/jobs/briefing.py, one job per user. `subscribed_only` leaves out the
    accounts that did not choose Slack, and is switched off by a dry run, which
    shows everyone's.

    One webhook, one channel: every user's briefing lands in the same place.
    That is the single-operator shape this app is built for (CONTRIBUTING.md, out of
    scope: teams); a second real user needs a destination per user first.

    The first delivery failure raises and ends the run — with one webhook, a
    refusal for one user is a refusal for all.
    """
    window = DayWindow.containing(now or datetime.now(UTC), tz)
    briefings: list[Briefing] = []
    async with session_factory() as session:
        # Filtered here rather than in SQL: fastapi-users types `is_active` as
        # a plain bool under TYPE_CHECKING, and there is one operator's worth
        # of rows in this table.
        users = await session.scalars(select(User).order_by(User.email))
        for user in users:
            if not user.is_active:
                continue
            if subscribed_only and not wants_slack(user):
                continue
            briefing = await gather_briefing(session, user, window)
            payload = render_slack(briefing, app_url=app_url)
            # urllib blocks; keep the event loop free rather than stalling
            # the session's connection for the duration of the request.
            await asyncio.to_thread(post, webhook_url, payload)
            # Not "delivered": `post` is injected, and a dry run reaches here
            # having printed rather than sent.
            logger.info("Briefing for %s: %s", user.email, payload["text"])
            briefings.append(briefing)
    return briefings
