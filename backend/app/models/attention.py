"""Who has not answered, who has gone quiet, and which project has stalled (#271).

The `?attention=` and `?quiet=` lists and the dashboard's counts of them filter
on these same expressions, over the same windows, so a number and the list
behind it cannot differ. All are computed per query, never stored, like
`next_step_exists`.

Its own module because the expressions need `Interaction` and `Task`, which
import the models they describe.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, DateTime, and_, cast, exists, false, or_
from sqlalchemy.orm import aliased

from app.archive import live
from app.models.contact import Contact
from app.models.interaction import Interaction, interaction_contacts, interaction_projects
from app.models.project import Project, project_tasks
from app.models.task import Task
from app.schemas.interaction import OUTBOUND_KINDS

if TYPE_CHECKING:
    # Only for the annotation: a model module does not pull in the briefing.
    from app.briefing import DayWindow

# A letter or mail older than this is no longer waiting for an answer, or every
# cold letter ever sent would count forever.
REPLY_DAYS = 90
# A prospect or customer with nothing for this long is untouched.
UNTOUCHED_DAYS = 90
# A running project with nothing for this long is quiet.
QUIET_DAYS = 30

# The lifecycle stages worth keeping in touch with. The operator sets the field,
# so they control what is counted.
KEEP_IN_TOUCH = ("prospect", "customer")


# How far past the moment it was filed an entry may be dated and still read as a
# log of something that happened: a client's clock running a little ahead.
CLOCK_SKEW = timedelta(minutes=5)


def _happened(entry: type[Interaction]) -> ColumnElement[bool]:
    """Confirmed, or filed after the fact.

    Agent and API logs leave `done` false, so it cannot be required. But an
    entry planned ahead and never confirmed is not contact just because its date
    has passed: the briefing still lists it as unconfirmed.
    """
    return or_(entry.done.is_(True), entry.occurred_at <= entry.created_at + CLOCK_SKEW)


def window_start(day: DayWindow, days: int) -> datetime:
    """Local midnight `days` calendar days before `day`."""
    return datetime.combine(day.today - timedelta(days=days), time.min, tzinfo=day.tz)


def awaiting_reply(since: datetime, now: datetime) -> ColumnElement[bool]:
    """A contact with a letter or mail sent since `since` and nothing back.

    Back means anything later that they sent, or a meeting or call with them. A
    second letter or a note does not count, nor does a plan never confirmed
    (`_happened`). Matched by contact only. A `do_not_contact` contact is not
    one to chase.
    """
    sent, answer = aliased(Interaction), aliased(Interaction)
    on_sent = interaction_contacts.alias()
    on_answer = interaction_contacts.alias()
    answered = (
        exists()
        .where(
            on_answer.c.contact_id == Contact.id,
            on_answer.c.interaction_id == answer.id,
            answer.user_id == Contact.user_id,
            live(answer),
            answer.occurred_at > sent.occurred_at,
            answer.occurred_at < now,
            _happened(answer),
            or_(
                answer.direction == "inbound",
                and_(answer.kind.in_(("meeting", "call")), answer.direction != "internal"),
            ),
        )
        .correlate(Contact, sent)
    )
    waiting = (
        exists()
        .where(
            on_sent.c.contact_id == Contact.id,
            on_sent.c.interaction_id == sent.id,
            sent.user_id == Contact.user_id,
            sent.done.is_(True),
            live(sent),
            sent.direction == "outbound",
            sent.kind.in_(sorted(OUTBOUND_KINDS)),
            sent.occurred_at >= since,
            sent.occurred_at < now,
            ~answered,
        )
        .correlate(Contact)
    )
    return and_(Contact.do_not_contact == false(), waiting)


def untouched(since: datetime, now: datetime) -> ColumnElement[bool]:
    """A prospect or customer, known since before `since`, with nothing since.

    An internal entry is not contact with them, and neither is a planned one that
    has not happened or was never confirmed (`_happened`).
    """
    touched = (
        exists()
        .where(
            interaction_contacts.c.contact_id == Contact.id,
            interaction_contacts.c.interaction_id == Interaction.id,
            Interaction.user_id == Contact.user_id,
            live(Interaction),
            Interaction.direction != "internal",
            _happened(Interaction),
            Interaction.occurred_at >= since,
            Interaction.occurred_at < now,
        )
        .correlate(Contact)
    )
    return and_(
        Contact.lifecycle_status.in_(KEEP_IN_TOUCH),
        Contact.do_not_contact == false(),
        # Stored without a timezone, as get_contact_timeline reads documents'.
        cast(Contact.created_at, DateTime(timezone=True)) < since,
        ~touched,
    )


def running_on(today: date) -> ColumnElement[bool]:
    """Started, and not ended before `today`: `statusOf` in the client."""
    return and_(
        Project.start_date <= today,
        or_(Project.end_date.is_(None), Project.end_date >= today),
    )


def quiet_project(today: date, since: datetime, now: datetime) -> ColumnElement[bool]:
    """A running project with no interaction, and no task created or completed,
    since `since`. One that started since then has not had the time to be quiet.
    """
    interaction = (
        exists()
        .where(
            interaction_projects.c.project_id == Project.id,
            interaction_projects.c.interaction_id == Interaction.id,
            Interaction.user_id == Project.user_id,
            live(Interaction),
            _happened(Interaction),
            Interaction.occurred_at >= since,
            Interaction.occurred_at < now,
        )
        .correlate(Project)
    )
    task = (
        exists()
        .where(
            project_tasks.c.project_id == Project.id,
            project_tasks.c.task_id == Task.id,
            Task.user_id == Project.user_id,
            live(Task),
            or_(
                and_(Task.created >= since, Task.created < now),
                and_(Task.done.is_(True), Task.completed_at >= since, Task.completed_at < now),
            ),
        )
        .correlate(Project)
    )
    # `since` is local midnight, so its date is the local day it starts.
    return and_(running_on(today), Project.start_date < since.date(), ~interaction, ~task)
