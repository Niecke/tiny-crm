"""Who is due to hear from me, and who is worth waking up again (#551).

One definition for the `/keep-in-touch` list, the briefing's section and the
dashboard's count, so the three cannot disagree (DASHBOARD.md, rule 4). All
days are calendar days in the operator's timezone, taken from the briefing's
`DayWindow`.

A contact is **due** for any of three reasons:

- `interval`: it has a `keep_in_touch_days` and nobody has been in touch for
  that long.
- `revisit_deal`: a deal with this contact was lost, its `revisit_at` has come,
  and nothing has been logged with the contact since.
- `completed_project`: no interval is set, the contact is on projects that have
  all ended, and 180 days have passed since the later of the last contact and
  the last end date.

The last two are the reactivation reasons: they need no interval, so an old
contact turns up without anyone having switched anything on.

**Last contact** is the latest non-`internal` interaction with the contact that
has happened: before the start of today, or earlier today and marked done. Like
the contact list's `?sort=last_contact`, an older row counts without `done`,
because agent and API logs leave it false; a call planned for this afternoon
does not count yet.

Nothing here is hidden by accident: an archived contact, one marked do not
contact, and one snoozed past today are left out whatever the reason.
`DayWindow` is imported for typing only, because app/briefing.py imports this
module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy import ColumnElement, Date, DateTime, Select, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.models.contact import Contact
from app.models.deal import OPEN_STAGES, Deal, revisit_due_on
from app.models.interaction import Interaction, interaction_contacts
from app.models.project import Project, project_contacts

if TYPE_CHECKING:
    from app.briefing import DayWindow

Reason = Literal["interval", "revisit_deal", "completed_project"]

# Quiet days after a project's end before its people are worth a message.
PROJECT_QUIET_DAYS = 180
# How long "snooze" hides a contact unless asked otherwise.
SNOOZE_DAYS = 30


@dataclass
class DueContact:
    contact: Contact
    reasons: list[Reason]
    # None when nothing has happened with the contact yet.
    last_contact_at: datetime | None
    # Calendar days since the last contact, or since the contact was created
    # when there was none.
    days_quiet: int
    last_interaction: Interaction | None = None
    open_deals: list[Deal] = field(default_factory=list)
    lost_deal: Deal | None = None
    project: Project | None = None


def happened(user_id: UUID, window: DayWindow) -> tuple[ColumnElement[bool], ...]:
    """The interactions that count as being in touch."""
    return (
        Interaction.user_id == user_id,
        live(Interaction),
        Interaction.direction != "internal",
        or_(
            Interaction.occurred_at < window.start,
            and_(Interaction.occurred_at < window.end, Interaction.done.is_(True)),
        ),
    )


def _local_day(moment: Any, window: DayWindow) -> ColumnElement[date]:
    """The calendar day of a timestamptz in the operator's timezone."""
    return cast(func.timezone(window.tz.key, moment), Date)


def due_contacts(
    user_id: UUID, window: DayWindow, *, skip_revisit_only: bool = False
) -> Select[Any]:
    """The due contacts as a select, longest without contact first.

    Columns: the contact, when they were last in touch, and one flag per reason
    (`interval_due`, `revisit_due`, `project_due`). `skip_revisit_only` leaves
    out those whose only reason is a lost deal, which the briefing lists
    already under "Lost deals to revisit".
    """
    today = window.today
    last = (
        select(
            interaction_contacts.c.contact_id.label("contact_id"),
            func.max(Interaction.occurred_at).label("at"),
        )
        .join(Interaction, Interaction.id == interaction_contacts.c.interaction_id)
        .where(*happened(user_id, window))
        .group_by(interaction_contacts.c.contact_id)
        .subquery("last_contact")
    )
    # The newest due revisit date of a contact's lost deals; per contact is
    # enough, because a deal stays only while its date is after the last contact
    # (and after a stop), which the newest one decides for all of them.
    lost = (
        select(Deal.contact_id.label("contact_id"), func.max(Deal.revisit_at).label("revisit_at"))
        .where(Deal.user_id == user_id, Deal.contact_id.is_not(None), live(Deal))
        .where(revisit_due_on(today))
        .group_by(Deal.contact_id)
        .subquery("lost_deals")
    )
    ended = (
        select(
            project_contacts.c.contact_id.label("contact_id"),
            func.max(Project.end_date).filter(Project.end_date < today).label("last_end"),
            func.count()
            .filter(or_(Project.end_date.is_(None), Project.end_date >= today))
            .label("running"),
        )
        .join(Project, Project.id == project_contacts.c.project_id)
        .where(Project.user_id == user_id, live(Project))
        .group_by(project_contacts.c.contact_id)
        .subquery("projects")
    )

    # created_at has no timezone; read it as the timeline reads Document.created_at.
    created = cast(Contact.created_at, DateTime(timezone=True))
    since = func.coalesce(last.c.at, created)
    last_day = _local_day(last.c.at, window)
    stopped = Contact.keep_in_touch_stopped_on

    interval_due = and_(
        Contact.keep_in_touch_days.is_not(None),
        _local_day(since, window) + Contact.keep_in_touch_days <= today,
    )
    # Reactivation counts only what is newer than the last contact and the stop.
    after = func.greatest(last_day, stopped)
    revisit_due = and_(
        lost.c.revisit_at.is_not(None),
        or_(after.is_(None), lost.c.revisit_at > after),
    )
    project_due = and_(
        Contact.keep_in_touch_days.is_(None),
        ended.c.last_end.is_not(None),
        ended.c.running == 0,
        or_(stopped.is_(None), ended.c.last_end > stopped),
        func.greatest(last_day, ended.c.last_end) + PROJECT_QUIET_DAYS <= today,
    )
    reasons = [interval_due, revisit_due, project_due]
    if skip_revisit_only:
        reasons = [interval_due, project_due]
    return (
        select(
            Contact,
            last.c.at.label("last_at"),
            interval_due.label("interval_due"),
            revisit_due.label("revisit_due"),
            project_due.label("project_due"),
        )
        .outerjoin(last, last.c.contact_id == Contact.id)
        .outerjoin(lost, lost.c.contact_id == Contact.id)
        .outerjoin(ended, ended.c.contact_id == Contact.id)
        .where(
            Contact.user_id == user_id,
            live(Contact),
            Contact.do_not_contact.is_(False),
            or_(
                Contact.keep_in_touch_snoozed_until.is_(None),
                Contact.keep_in_touch_snoozed_until <= today,
            ),
            or_(*reasons),
        )
        .order_by(since.asc(), Contact.id.asc())
    )


async def load_due(
    session: AsyncSession,
    user_id: UUID,
    window: DayWindow,
    *,
    skip: int = 0,
    limit: int | None = None,
    skip_revisit_only: bool = False,
) -> list[DueContact]:
    """One page of the due contacts, each with what its row shows.

    The last interaction, the open deals, the lost deal and the finished
    project are each one query for the whole page, not one per row.
    """
    query = due_contacts(user_id, window, skip_revisit_only=skip_revisit_only).offset(skip)
    if limit is not None:
        query = query.limit(limit)
    rows = (await session.execute(query)).all()
    if not rows:
        return []
    ids = [row.Contact.id for row in rows]

    # The interaction behind "last contact", the one the row names.
    last_interactions = await _last_interactions(session, user_id, window, ids)
    open_deals: dict[UUID, list[Deal]] = {}
    lost_deals: dict[UUID, list[Deal]] = {}
    for deal in await session.scalars(
        select(Deal)
        .where(Deal.user_id == user_id, Deal.contact_id.in_(ids), live(Deal))
        .where(or_(Deal.stage.in_(OPEN_STAGES), revisit_due_on(window.today)))
        .order_by(Deal.stage_changed_at.desc(), Deal.id.asc())
    ):
        assert deal.contact_id is not None
        if deal.stage == "lost":
            lost_deals.setdefault(deal.contact_id, []).append(deal)
        else:
            open_deals.setdefault(deal.contact_id, []).append(deal)
    finished: dict[UUID, list[Project]] = {}
    for contact_id, project in await session.execute(
        select(project_contacts.c.contact_id, Project)
        .join(Project, Project.id == project_contacts.c.project_id)
        .where(
            Project.user_id == user_id,
            project_contacts.c.contact_id.in_(ids),
            live(Project),
            Project.end_date < window.today,
        )
        .order_by(Project.end_date.desc(), Project.id.asc())
    ):
        finished.setdefault(contact_id, []).append(project)

    due: list[DueContact] = []
    for row in rows:
        contact: Contact = row.Contact
        reasons: list[Reason] = []
        if row.interval_due:
            reasons.append("interval")
        last_day = window.local(row.last_at).date() if row.last_at is not None else None
        after = max((d for d in (last_day, contact.keep_in_touch_stopped_on) if d), default=None)
        lost = next(
            (
                d
                for d in sorted(
                    lost_deals.get(contact.id, []), key=lambda d: d.revisit_at or date.min
                )
                if d.revisit_at is not None and (after is None or d.revisit_at > after)
            ),
            None,
        )
        if row.revisit_due and lost is not None:
            reasons.append("revisit_deal")
        project = next(iter(finished.get(contact.id, [])), None)
        if row.project_due and project is not None:
            reasons.append("completed_project")
        if last_day is not None:
            quiet_from = last_day
        else:
            # Never in touch: counted from when the contact was filed.
            quiet_from = window.local(contact.created_at.replace(tzinfo=UTC)).date()
        due.append(
            DueContact(
                contact=contact,
                reasons=reasons,
                last_contact_at=row.last_at,
                days_quiet=max(0, (window.today - quiet_from).days),
                last_interaction=last_interactions.get(contact.id),
                open_deals=open_deals.get(contact.id, []),
                lost_deal=lost if "revisit_deal" in reasons else None,
                project=project if "completed_project" in reasons else None,
            )
        )
    return due


async def _last_interactions(
    session: AsyncSession, user_id: UUID, window: DayWindow, ids: list[UUID]
) -> dict[UUID, Interaction]:
    """Each contact's latest counted interaction: one query for the page."""
    result = await session.execute(
        select(interaction_contacts.c.contact_id, Interaction)
        .join(interaction_contacts, interaction_contacts.c.interaction_id == Interaction.id)
        .where(*happened(user_id, window), interaction_contacts.c.contact_id.in_(ids))
        .distinct(interaction_contacts.c.contact_id)
        .order_by(
            interaction_contacts.c.contact_id,
            Interaction.occurred_at.desc(),
            Interaction.id.asc(),
        )
    )
    return {contact_id: interaction for contact_id, interaction in result.all()}


def snoozed_until(window: DayWindow, days: int = SNOOZE_DAYS) -> date:
    return window.today + timedelta(days=days)
