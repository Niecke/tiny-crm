"""GET /keep-in-touch and its actions (#551): the due rules, the day boundaries,
the tenancy.

Rows are written through the models, as in test_briefing.py: what matters is
*when* things fall relative to a calendar day in the operator's timezone.

The clock is pinned to 07:00 Berlin time on Friday 4 September 2026.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import AuditEvent
from app.config import settings
from app.main import app
from app.models import Contact, Deal, Interaction, Project
from app.routers.briefing import current_time
from tests.conftest import Account

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 9, 4, 7, 0, tzinfo=BERLIN)
TODAY = date(2026, 9, 4)

Sessions = async_sessionmaker[AsyncSession]


def berlin(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=BERLIN)


def days_ago(n: int, at: str = "12:00") -> datetime:
    return berlin(f"{(TODAY - timedelta(days=n)).isoformat()}T{at}")


@pytest.fixture(autouse=True)
def pinned_clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    monkeypatch.setattr(settings, "briefing_timezone", "Europe/Berlin")

    def pin(moment: datetime) -> None:
        app.dependency_overrides[current_time] = lambda: moment

    pin(NOW)
    return pin


async def _seed(session_factory: Sessions, *rows: Any) -> None:
    async with session_factory() as session:
        session.add_all(rows)
        await session.commit()


def contact(account: Account, name: str = "Ada", *, filed: int = 400, **fields: Any) -> Contact:
    """A contact filed `filed` days ago, so "never contacted" falls back on that."""
    fields.setdefault("created_at", days_ago(filed).replace(tzinfo=None))
    return Contact(id=fields.pop("id", None), user_id=account.id, name=name, **fields)


def talked(
    account: Account,
    who: Contact,
    when: datetime,
    *,
    direction: str = "outbound",
    done: bool = False,
) -> Interaction:
    interaction = Interaction(
        user_id=account.id,
        kind="call",
        direction=direction,
        subject="About the framework contract",
        occurred_at=when,
        done=done,
    )
    interaction.contacts.append(who)
    return interaction


async def due(client: AsyncClient, account: Account, **params: Any) -> dict[str, Any]:
    response = await client.get("/keep-in-touch/", params=params, headers=account.headers)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def names(page: dict[str, Any]) -> list[str]:
    return [row["contact"]["name"] for row in page["items"]]


# --- the interval ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("quiet_days", "listed"), [(89, False), (90, True), (91, True)], ids=["before", "on", "after"]
)
async def test_interval_is_due_on_its_day(
    client: AsyncClient, session_factory: Sessions, alice: Account, quiet_days: int, listed: bool
) -> None:
    ada = contact(alice, keep_in_touch_days=90)
    await _seed(session_factory, ada, talked(alice, ada, days_ago(quiet_days)))
    page = await due(client, alice)
    assert (names(page) == ["Ada"]) is listed
    if listed:
        row = page["items"][0]
        assert row["reasons"] == ["interval"]
        assert row["days_quiet"] == quiet_days
        assert row["last_interaction"]["subject"] == "About the framework contract"


async def test_local_day_not_utc_day(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    # 00:30 Berlin on the day 30 days ago is the evening before in UTC: by the
    # local calendar it is still 30 days, and the contact is due today.
    ada = contact(alice, keep_in_touch_days=30)
    await _seed(session_factory, ada, talked(alice, ada, days_ago(30, "00:30")))
    assert names(await due(client, alice)) == ["Ada"]
    # And one minute into the 29th local day is not.
    bea = contact(alice, "Bea", keep_in_touch_days=30)
    await _seed(session_factory, bea, talked(alice, bea, days_ago(29, "00:01")))
    assert names(await due(client, alice)) == ["Ada"]


async def test_never_contacted_counts_from_creation(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    await _seed(
        session_factory,
        contact(alice, "Old", filed=100, keep_in_touch_days=90),
        contact(alice, "New", filed=10, keep_in_touch_days=90),
        contact(alice, "Off", filed=900),
    )
    page = await due(client, alice)
    assert names(page) == ["Old"]
    assert page["items"][0]["last_contact_at"] is None
    assert page["items"][0]["days_quiet"] == 100


async def test_only_real_conversations_reset_it(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    ada = contact(alice, "Internal", keep_in_touch_days=30)
    bea = contact(alice, "Planned today", keep_in_touch_days=30)
    cy = contact(alice, "Done today", keep_in_touch_days=30)
    di = contact(alice, "Logged", keep_in_touch_days=30)
    archived = talked(alice, di, days_ago(1))
    archived.archived_at = days_ago(0)
    await _seed(
        session_factory,
        ada,
        bea,
        cy,
        di,
        talked(alice, ada, days_ago(1), direction="internal"),
        # A call planned for this afternoon has not happened yet ...
        talked(alice, bea, berlin("2026-09-04T15:00")),
        # ... one that was done this morning has ...
        talked(alice, cy, berlin("2026-09-04T06:00"), done=True),
        archived,
    )
    # All three fall back on the day they were filed, so their order is by id.
    assert sorted(names(await due(client, alice))) == ["Internal", "Logged", "Planned today"]


async def test_order_and_paging(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    people = [contact(alice, f"C{n}", keep_in_touch_days=30) for n in range(3)]
    await _seed(
        session_factory,
        *people,
        talked(alice, people[0], days_ago(40)),
        talked(alice, people[1], days_ago(90)),
        talked(alice, people[2], days_ago(60)),
    )
    page = await due(client, alice)
    assert names(page) == ["C1", "C2", "C0"]
    assert page["total"] == 3
    second = await due(client, alice, skip=1, limit=1)
    assert names(second) == ["C2"]
    assert second["total"] == 3


async def test_archived_and_do_not_contact_are_never_listed(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    await _seed(
        session_factory,
        contact(alice, "Archived", keep_in_touch_days=30, archived_at=days_ago(1)),
        contact(alice, "Silent", keep_in_touch_days=30, do_not_contact=True),
        contact(alice, "Fine", keep_in_touch_days=30),
    )
    assert names(await due(client, alice)) == ["Fine"]


# --- reactivation ------------------------------------------------------------


def lost_deal(account: Account, who: Contact, revisit: date, **fields: Any) -> Deal:
    return Deal(
        user_id=account.id,
        title="Framework",
        stage="lost",
        stage_changed_at=days_ago(100),
        contact=who,
        revisit_at=revisit,
        lost_category="timing",
        **fields,
    )


@pytest.mark.parametrize(
    ("offset", "listed"), [(1, False), (0, True), (-1, True)], ids=["tomorrow", "today", "past"]
)
async def test_lost_deal_is_due_from_its_revisit_date(
    client: AsyncClient, session_factory: Sessions, alice: Account, offset: int, listed: bool
) -> None:
    ada = contact(alice)
    await _seed(session_factory, ada, lost_deal(alice, ada, TODAY + timedelta(days=offset)))
    page = await due(client, alice)
    assert (names(page) == ["Ada"]) is listed
    if listed:
        assert page["items"][0]["reasons"] == ["revisit_deal"]
        assert page["items"][0]["lost_deal"]["title"] == "Framework"


async def test_contact_after_the_revisit_date_clears_it(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    ada = contact(alice)
    bea = contact(alice, "Bea")
    await _seed(
        session_factory,
        ada,
        bea,
        lost_deal(alice, ada, TODAY - timedelta(days=10)),
        lost_deal(alice, bea, TODAY - timedelta(days=10)),
        talked(alice, ada, days_ago(10)),
        talked(alice, bea, days_ago(11)),
    )
    assert names(await due(client, alice)) == ["Bea"]


def project(account: Account, who: Contact, ended: date | None, name: str = "Portal") -> Project:
    p = Project(user_id=account.id, name=name, start_date=date(2025, 1, 1), end_date=ended)
    p.contacts.append(who)
    return p


@pytest.mark.parametrize(
    ("quiet", "listed"), [(179, False), (180, True), (181, True)], ids=["before", "on", "after"]
)
async def test_finished_project_goes_quiet_after_180_days(
    client: AsyncClient, session_factory: Sessions, alice: Account, quiet: int, listed: bool
) -> None:
    ada = contact(alice)
    await _seed(session_factory, ada, project(alice, ada, TODAY - timedelta(days=quiet)))
    page = await due(client, alice)
    assert (names(page) == ["Ada"]) is listed
    if listed:
        assert page["items"][0]["reasons"] == ["completed_project"]
        assert page["items"][0]["project"]["name"] == "Portal"


async def test_project_reason_needs_no_running_project_and_no_interval(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    running = contact(alice, "Running")
    open_ended = contact(alice, "Open ended")
    interval = contact(alice, "Interval", keep_in_touch_days=700)
    spoke = contact(alice, "Spoke")
    await _seed(
        session_factory,
        running,
        open_ended,
        interval,
        spoke,
        project(alice, running, TODAY - timedelta(days=400)),
        project(alice, running, TODAY + timedelta(days=5), "Next"),
        project(alice, open_ended, TODAY - timedelta(days=400)),
        project(alice, open_ended, None, "Ongoing"),
        project(alice, interval, TODAY - timedelta(days=400)),
        project(alice, spoke, TODAY - timedelta(days=400)),
        talked(alice, spoke, days_ago(100)),
    )
    # The interval one is not due either: 700 days is a long way off.
    assert names(await due(client, alice)) == []


async def test_several_reasons_make_one_row(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    ada = contact(alice, keep_in_touch_days=30)
    await _seed(
        session_factory,
        ada,
        lost_deal(alice, ada, TODAY - timedelta(days=2)),
        Deal(
            user_id=alice.id,
            title="Open one",
            stage="proposal",
            stage_changed_at=days_ago(3),
            contact=ada,
        ),
    )
    page = await due(client, alice)
    assert page["total"] == 1
    row = page["items"][0]
    assert row["reasons"] == ["interval", "revisit_deal"]
    assert [d["title"] for d in row["open_deals"]] == ["Open one"]


# --- snooze and stop ------------------------------------------------------------


async def test_snooze_hides_for_30_days_and_leaves_a_history_entry(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    ada = contact(alice, keep_in_touch_days=30)
    await _seed(session_factory, ada)
    snoozed = await client.post(f"/keep-in-touch/{ada.id}/snooze", headers=alice.headers)
    assert snoozed.status_code == 200
    assert snoozed.json()["keep_in_touch_snoozed_until"] == "2026-10-04"
    assert names(await due(client, alice)) == []
    # Until that day: hidden; on it: back.
    pinned_clock(berlin("2026-10-03T07:00"))
    assert names(await due(client, alice)) == []
    pinned_clock(berlin("2026-10-04T07:00"))
    assert names(await due(client, alice)) == ["Ada"]
    async with session_factory() as session:
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.entity_id == ada.id))
        ).all()
    assert [e.changes for e in events] == [
        {"keep_in_touch_snoozed_until": {"old": None, "new": "2026-10-04"}}
    ]


async def test_snooze_days_are_bounded(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    ada = contact(alice, keep_in_touch_days=30)
    await _seed(session_factory, ada)
    for days in (0, 366):
        response = await client.post(
            f"/keep-in-touch/{ada.id}/snooze", json={"days": days}, headers=alice.headers
        )
        assert response.status_code == 422
    ok = await client.post(
        f"/keep-in-touch/{ada.id}/snooze", json={"days": 7}, headers=alice.headers
    )
    assert ok.json()["keep_in_touch_snoozed_until"] == "2026-09-11"


async def test_stop_switches_off_and_a_newer_revisit_date_brings_them_back(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    pinned_clock: Callable[[datetime], None],
) -> None:
    ada = contact(
        alice, keep_in_touch_days=30, keep_in_touch_snoozed_until=TODAY + timedelta(days=5)
    )
    deal = lost_deal(alice, ada, TODAY - timedelta(days=3))
    await _seed(session_factory, ada, deal)
    # The snooze would hide them; stop clears that too.
    stopped = await client.post(f"/keep-in-touch/{ada.id}/stop", headers=alice.headers)
    body = stopped.json()
    assert body["keep_in_touch_days"] is None
    assert body["keep_in_touch_snoozed_until"] is None
    assert body["keep_in_touch_stopped_on"] == "2026-09-04"
    assert names(await due(client, alice)) == []
    # A lost deal whose revisit date is after the stop brings them back.
    async with session_factory() as session:
        row = await session.get(Deal, deal.id)
        assert row is not None
        row.revisit_at = date(2026, 9, 20)
        await session.commit()
    pinned_clock(berlin("2026-09-21T07:00"))
    assert names(await due(client, alice)) == ["Ada"]
    async with session_factory() as session:
        events = (
            await session.scalars(select(AuditEvent).where(AuditEvent.entity_id == ada.id))
        ).all()
    assert len(events) == 1
    assert events[0].changes["keep_in_touch_days"] == {"old": 30, "new": None}


async def test_stopped_project_reason_returns_only_with_a_later_end(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    ada = contact(alice)
    await _seed(session_factory, ada, project(alice, ada, TODAY - timedelta(days=300)))
    assert names(await due(client, alice)) == ["Ada"]
    await client.post(f"/keep-in-touch/{ada.id}/stop", headers=alice.headers)
    assert names(await due(client, alice)) == []


# --- bulk ----------------------------------------------------------------------


async def test_bulk_sets_the_interval_for_every_contact_with_all_tags(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    both = contact(alice, "Both", tags=["partner", "agency"])
    one = contact(alice, "One", tags=["partner"])
    gone = contact(alice, "Gone", tags=["partner", "agency"], archived_at=days_ago(1))
    already = contact(alice, "Already", tags=["partner", "agency"], keep_in_touch_days=90)
    await _seed(session_factory, both, one, gone, already)
    response = await client.post(
        "/keep-in-touch/bulk",
        json={"tags": ["partner", "agency"], "keep_in_touch_days": 90},
        headers=alice.headers,
    )
    assert response.json() == {"updated": 1}
    async with session_factory() as session:
        days = {c.name: c.keep_in_touch_days for c in await session.scalars(select(Contact))}
        events = (await session.scalars(select(AuditEvent))).all()
    assert days == {"Both": 90, "One": None, "Gone": None, "Already": 90}
    assert [e.entity_id for e in events] == [both.id]
    off = await client.post(
        "/keep-in-touch/bulk",
        json={"tags": ["agency"], "keep_in_touch_days": None},
        headers=alice.headers,
    )
    assert off.json() == {"updated": 2}


@pytest.mark.parametrize("tags", [[], ["", "  "]])
async def test_bulk_needs_a_tag(client: AsyncClient, alice: Account, tags: list[str]) -> None:
    response = await client.post(
        "/keep-in-touch/bulk", json={"tags": tags, "keep_in_touch_days": 30}, headers=alice.headers
    )
    assert response.status_code == 422


@pytest.mark.parametrize("days", [0, 731])
async def test_bulk_interval_is_bounded(client: AsyncClient, alice: Account, days: int) -> None:
    response = await client.post(
        "/keep-in-touch/bulk",
        json={"tags": ["x"], "keep_in_touch_days": days},
        headers=alice.headers,
    )
    assert response.status_code == 422


# --- tenancy -------------------------------------------------------------------


async def test_nobody_sees_or_touches_another_users_rows(
    client: AsyncClient, session_factory: Sessions, alice: Account, bob: Account
) -> None:
    mine = contact(alice, "Mine", keep_in_touch_days=30, tags=["t"])
    theirs = contact(bob, "Theirs", keep_in_touch_days=30, tags=["t"])
    await _seed(session_factory, mine, theirs)
    assert names(await due(client, alice)) == ["Mine"]
    assert names(await due(client, bob)) == ["Theirs"]
    for action in ("snooze", "stop"):
        response = await client.post(f"/keep-in-touch/{theirs.id}/{action}", headers=alice.headers)
        assert response.status_code == 404
    bulk = await client.post(
        "/keep-in-touch/bulk",
        json={"tags": ["t"], "keep_in_touch_days": 7},
        headers=alice.headers,
    )
    assert bulk.json() == {"updated": 1}
    async with session_factory() as session:
        other = await session.get(Contact, theirs.id)
        assert other is not None
        assert other.keep_in_touch_days == 30


async def test_archived_contact_cannot_be_snoozed(
    client: AsyncClient, session_factory: Sessions, alice: Account
) -> None:
    ada = contact(alice, archived_at=days_ago(1))
    await _seed(session_factory, ada)
    response = await client.post(f"/keep-in-touch/{ada.id}/snooze", headers=alice.headers)
    assert response.status_code == 409


async def test_requires_login(client: AsyncClient) -> None:
    assert (await client.get("/keep-in-touch/")).status_code == 401
