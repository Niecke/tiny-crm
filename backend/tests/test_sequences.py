"""Outreach sequences (#548): templates, enrolling, moving along, ending."""

import ast
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Self
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import sequences
from app.auth.users import User, UserManager
from app.config import settings
from app.models.sequence import SequenceTemplate
from app.models.task import Task
from app.recurrence import follow_up_due
from tests.conftest import Account, create_resource

VERSIONS = Path(__file__).resolve().parent.parent / "alembic" / "versions"


def step(
    offset: int = 1,
    channel: str = "letter",
    title: str = "Step {contact}",
    *,
    only_if_previous_done: bool = False,
    note: str | None = None,
) -> dict[str, Any]:
    return {
        "offset_days": offset,
        "channel": channel,
        "title": title,
        "note": note,
        "only_if_previous_done": only_if_previous_done,
    }


async def template(
    client: AsyncClient,
    account: Account,
    steps: list[dict[str, Any]] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    body = {
        "name": "Letters",
        "steps": steps or [step(0, title="One {contact}"), step(5, title="Two {contact}")],
        **fields,
    }
    return await create_resource(client, account, "/sequences/templates", body)


async def deal(
    client: AsyncClient, account: Account, contact: dict[str, Any] | None = None, **fields: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {"title": "ACME outreach", "stage": "draft", **fields}
    if contact is not None:
        body["contact_id"] = contact["id"]
    return await create_resource(client, account, "/deals/", body)


async def contact(client: AsyncClient, account: Account, **fields: Any) -> dict[str, Any]:
    return await create_resource(client, account, "/contacts/", {"name": "Maria Huber", **fields})


async def enroll(
    client: AsyncClient, account: Account, template_id: str, deal_id: str, expect: int = 201
) -> dict[str, Any]:
    response = await client.post(
        "/sequences/enrollments",
        json={"sequence_template_id": template_id, "deal_id": deal_id},
        headers=account.headers,
    )
    assert response.status_code == expect, response.text
    body: dict[str, Any] = response.json()
    return body


async def get_enrollment(client: AsyncClient, account: Account, deal_id: str) -> dict[str, Any]:
    response = await client.get(
        "/sequences/enrollments", params={"deal_id": deal_id}, headers=account.headers
    )
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    assert len(items) == 1
    return items[0]


async def tick(client: AsyncClient, account: Account, task_id: str, done: bool = True) -> Any:
    response = await client.patch(f"/tasks/{task_id}", json={"done": done}, headers=account.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def get_task(client: AsyncClient, account: Account, task_id: str) -> dict[str, Any]:
    response = await client.get(f"/tasks/{task_id}", headers=account.headers)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


async def get_deal(client: AsyncClient, account: Account, deal_id: str) -> dict[str, Any]:
    response = await client.get(f"/deals/{deal_id}", headers=account.headers)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


async def task_count(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(Task)) or 0


async def inbound(
    client: AsyncClient, account: Account, *, minutes_ago: int = 0, **links: Any
) -> dict[str, Any]:
    return await create_resource(
        client,
        account,
        "/interactions/",
        {
            "kind": "email",
            "direction": "inbound",
            "subject": "Re: your letter",
            "occurred_at": (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(),
            "done": True,
            **links,
        },
    )


# --- Templates -------------------------------------------------------------


async def test_a_template_can_be_listed_created_edited_and_deleted(
    client: AsyncClient, alice: Account
) -> None:
    created = await template(client, alice, end_action="lost", end_revisit_days=90)
    assert created["end_action"] == "lost"
    assert created["end_revisit_days"] == 90
    assert [s["title"] for s in created["steps"]] == ["One {contact}", "Two {contact}"]

    listed = await client.get("/sequences/templates", headers=alice.headers)
    assert [t["id"] for t in listed.json()["items"]] == [created["id"]]

    edited = await client.patch(
        f"/sequences/templates/{created['id']}",
        json={"name": "Renamed", "steps": [step(2, "call", "Ring {contact}")], "version": 1},
        headers=alice.headers,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["name"] == "Renamed"
    assert edited.json()["steps"][0]["channel"] == "call"
    assert edited.json()["version"] == 2

    stale = await client.patch(
        f"/sequences/templates/{created['id']}",
        json={"name": "Again", "version": 1},
        headers=alice.headers,
    )
    assert stale.status_code == 409

    gone = await client.delete(f"/sequences/templates/{created['id']}", headers=alice.headers)
    assert gone.status_code == 204
    missing = await client.get(f"/sequences/templates/{created['id']}", headers=alice.headers)
    assert missing.status_code == 404


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [step(0, title="Hello {nobody}")],
        [step(0, only_if_previous_done=True)],
        [step(366)],
        [step(0, "fax")],
        [step(0, title="")],
        [step(0)] * 21,
    ],
)
async def test_an_invalid_template_is_refused(
    client: AsyncClient, alice: Account, steps: list[dict[str, Any]]
) -> None:
    response = await client.post(
        "/sequences/templates", json={"name": "Bad", "steps": steps}, headers=alice.headers
    )
    assert response.status_code == 422


async def test_end_revisit_days_are_bounded(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/sequences/templates",
        json={"name": "Bad", "steps": [step(0)], "end_revisit_days": 0},
        headers=alice.headers,
    )
    assert response.status_code == 422


async def test_another_users_template_is_a_404(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    created = await template(client, alice)
    path = f"/sequences/templates/{created['id']}"

    assert (await client.get(path, headers=bob.headers)).status_code == 404
    assert (await client.patch(path, json={"name": "x"}, headers=bob.headers)).status_code == 404
    assert (await client.delete(path, headers=bob.headers)).status_code == 404
    assert (await client.get("/sequences/templates", headers=bob.headers)).json()["items"] == []
    bobs_deal = await deal(client, bob)
    await enroll(client, bob, created["id"], bobs_deal["id"], expect=404)


async def test_another_users_deal_and_enrollment_are_a_404(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    mine = await template(client, alice)
    alices_deal = await deal(client, alice)
    await enroll(client, bob, mine["id"], alices_deal["id"], expect=404)
    enrollment = await enroll(client, alice, mine["id"], alices_deal["id"])

    for action in ("skip", "stop"):
        response = await client.post(
            f"/sequences/enrollments/{enrollment['id']}/{action}", headers=bob.headers
        )
        assert response.status_code == 404
    listed = await client.get("/sequences/enrollments", headers=bob.headers)
    assert listed.json()["items"] == []


# --- Seeding ---------------------------------------------------------------


async def test_a_new_account_gets_the_default_template(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        from fastapi_users.db import SQLAlchemyUserDatabase

        from app.schemas.user import UserCreate

        manager = UserManager(SQLAlchemyUserDatabase(session, User))
        user = await manager.create(
            UserCreate(email="new@example.com", password="correct horse battery staple")
        )
        templates = (
            await session.scalars(
                select(SequenceTemplate).where(SequenceTemplate.user_id == user.id)
            )
        ).all()

    assert [t.name for t in templates] == [sequences.DEFAULT_TEMPLATE_NAME]
    assert templates[0].steps == sequences.DEFAULT_STEPS
    assert templates[0].end_action == "lost"
    assert templates[0].end_revisit_days == 180


def test_the_migration_seeds_the_same_template_as_the_app() -> None:
    path = next(VERSIONS.glob("*_outreach_sequences.py"))
    literals: dict[str, object] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name.startswith("DEFAULT_"):
                literals[name] = ast.literal_eval(node.value)

    assert literals == {
        "DEFAULT_NAME": sequences.DEFAULT_TEMPLATE_NAME,
        "DEFAULT_END_ACTION": sequences.DEFAULT_END_ACTION,
        "DEFAULT_REVISIT_DAYS": sequences.DEFAULT_REVISIT_DAYS,
        "DEFAULT_STEPS": sequences.DEFAULT_STEPS,
    }


# --- Enrolling -------------------------------------------------------------


async def test_enrolling_opens_the_first_step_as_a_task(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice, [step(0, title="Send letter to {contact}", note="Use A4")])
    the_deal = await deal(client, alice, maria)

    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    assert enrollment["status"] == "active"
    assert enrollment["template_name"] == "Letters"
    assert (enrollment["current_position"], enrollment["step_count"]) == (1, 1)
    assert enrollment["deal_title"] == "ACME outreach"
    assert enrollment["contact_name"] == "Maria Huber"
    task = await get_task(client, alice, enrollment["current_task_id"])
    assert task["title"] == "Send letter to Maria Huber"
    assert task["description"] == "Use A4"
    assert task["deal_id"] == the_deal["id"]
    assert task["contact_id"] == maria["id"]
    assert task["done"] is False
    expected = follow_up_due(datetime.now(UTC), 0)
    assert datetime.fromisoformat(task["due_date"]) == expected
    assert enrollment["next_due"] == task["due_date"]


async def test_titles_fall_back_to_the_organization_then_the_deal(
    client: AsyncClient, alice: Account
) -> None:
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME GmbH"})
    tpl = await template(
        client, alice, [step(0, title="Write {contact} at {organization} about {deal}")]
    )
    with_org = await deal(client, alice, organization_id=org["id"])
    bare = await deal(client, alice, title="Bare deal")

    first = await enroll(client, alice, tpl["id"], with_org["id"])
    second = await enroll(client, alice, tpl["id"], bare["id"])

    assert (await get_task(client, alice, first["current_task_id"]))["title"] == (
        "Write ACME GmbH at ACME GmbH about ACME outreach"
    )
    assert (await get_task(client, alice, second["current_task_id"]))["title"] == (
        "Write Bare deal at Bare deal about Bare deal"
    )


async def test_a_deal_has_at_most_one_active_enrollment(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await enroll(client, alice, tpl["id"], the_deal["id"], expect=409)


async def test_only_a_draft_or_lead_deal_can_start_one(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    lead = await deal(client, alice, stage="lead")
    qualified = await deal(client, alice, stage="qualified")

    await enroll(client, alice, tpl["id"], lead["id"])
    await enroll(client, alice, tpl["id"], qualified["id"], expect=409)


async def test_an_archived_deal_cannot_start_one(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await client.post(f"/deals/{the_deal['id']}/archive", headers=alice.headers)

    await enroll(client, alice, tpl["id"], the_deal["id"], expect=409)


async def test_do_not_contact_cannot_start_one(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    blocked = await contact(client, alice, do_not_contact=True)
    blocked_org = await create_resource(
        client, alice, "/organizations/", {"name": "No Thanks", "do_not_contact": True}
    )

    await enroll(client, alice, tpl["id"], (await deal(client, alice, blocked))["id"], 409)
    org_deal = await deal(client, alice, organization_id=blocked_org["id"])
    await enroll(client, alice, tpl["id"], org_deal["id"], expect=409)


async def test_an_email_step_needs_a_basis_to_email(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice, [step(0, "email", "Mail {contact}")])
    postal = await contact(client, alice)
    allowed = await contact(client, alice, name="Ada", first_contact_basis="consent_given")

    refused = await enroll(client, alice, tpl["id"], (await deal(client, alice, postal))["id"], 422)
    assert "email" in refused["detail"].lower()
    await enroll(client, alice, tpl["id"], (await deal(client, alice, allowed))["id"])


async def test_an_email_step_is_skipped_when_the_basis_is_withdrawn_mid_run(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice, first_contact_basis="consent_given")
    tpl = await template(
        client,
        alice,
        [step(0, title="Letter"), step(2, "email", "Mail"), step(3, title="Call", channel="call")],
    )
    the_deal = await deal(client, alice, maria)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.patch(
        f"/contacts/{maria['id']}",
        json={"first_contact_basis": "postal_or_in_person_only"},
        headers=alice.headers,
    )

    done = await tick(client, alice, enrollment["current_task_id"])

    assert done["sequence"]["next_task"]["title"] == "Call"
    steps = (await get_enrollment(client, alice, the_deal["id"]))["steps"]
    assert [(s["status"], s["skip_reason"]) for s in steps] == [
        ("done", None),
        ("skipped", "email_not_allowed"),
        ("open", None),
    ]


async def test_starting_with_a_foreign_template_changes_nothing(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    foreign = await template(client, bob)
    the_deal = await deal(client, alice)

    await enroll(client, alice, foreign["id"], the_deal["id"], expect=404)
    assert await task_count(session_factory) == 0


# --- Moving along ----------------------------------------------------------


async def test_ticking_a_step_opens_the_next_one_from_the_completion_day(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    tpl = await template(client, alice, [step(0, title="One"), step(10, title="Two")])
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    # Pin the clock: the work is finished on 3 March 2027, long after it was due.
    moment = datetime(2027, 3, 3, 14, 30, tzinfo=UTC)

    class Pinned(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            return cls.fromtimestamp(moment.timestamp(), tz or UTC)

    monkeypatch.setattr("app.routers.tasks.datetime", Pinned)
    done = await tick(client, alice, enrollment["current_task_id"])

    next_task = done["sequence"]["next_task"]
    assert done["sequence"]["status"] == "active"
    assert datetime.fromisoformat(next_task["due_date"]) == follow_up_due(moment, 10)
    assert datetime.fromisoformat(next_task["due_date"]).date() == date(2027, 3, 13)
    current = await get_enrollment(client, alice, the_deal["id"])
    assert current["current_position"] == 2
    assert current["current_task_id"] == next_task["id"]


async def test_re_ticking_a_finished_step_creates_nothing(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    first = enrollment["current_task_id"]
    await tick(client, alice, first)
    after_first = await task_count(session_factory)

    await tick(client, alice, first, done=False)
    again = await tick(client, alice, first)

    assert after_first == 2
    assert await task_count(session_factory) == 2
    assert again["sequence"] is None
    assert again["is_sequence_step"] is True


async def test_only_the_current_step_has_an_open_task(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice, [step(0), step(1), step(2)])
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    open_tasks = await client.get(
        "/tasks/", params={"deal_id": the_deal["id"]}, headers=alice.headers
    )
    assert open_tasks.json()["total"] == 1


async def test_a_plain_task_is_not_a_sequence(client: AsyncClient, alice: Account) -> None:
    task = await create_resource(client, alice, "/tasks/", {"title": "Plain"})
    assert (await tick(client, alice, task["id"]))["sequence"] is None


async def test_skip_archives_the_task_and_moves_on(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice, [step(0, title="One"), step(4, title="Two")])
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    first = enrollment["current_task_id"]

    response = await client.post(
        f"/sequences/enrollments/{enrollment['id']}/skip", headers=alice.headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["current_position"] == 2
    assert [(s["status"], s["skip_reason"]) for s in body["steps"]] == [
        ("skipped", "manual"),
        ("open", None),
    ]
    archived = await get_task(client, alice, first)
    assert archived["archived_at"] is not None
    assert archived["done"] is False


async def test_a_conditional_step_is_skipped_after_a_skipped_one_and_days_still_count(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(
        client,
        alice,
        [
            step(0, title="One"),
            step(10, "linkedin_request", "Two"),
            step(3, "linkedin_message", "Three", only_if_previous_done=True),
            step(15, title="Four"),
        ],
    )
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await tick(client, alice, enrollment["current_task_id"])

    skipped = await client.post(
        f"/sequences/enrollments/{enrollment['id']}/skip", headers=alice.headers
    )

    body = skipped.json()
    assert [(s["status"], s["skip_reason"]) for s in body["steps"]] == [
        ("done", None),
        ("skipped", "manual"),
        ("skipped", "previous_skipped"),
        ("open", None),
    ]
    assert body["current_position"] == 4
    # 3 + 15 days after the skip, not 15.
    due = datetime.fromisoformat(body["next_due"])
    assert due == follow_up_due(datetime.now(UTC), 18)


async def test_a_conditional_step_runs_after_a_done_one(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(
        client, alice, [step(0, title="One"), step(3, title="Two", only_if_previous_done=True)]
    )
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    done = await tick(client, alice, enrollment["current_task_id"])

    assert done["sequence"]["next_task"]["title"] == "Two"


async def test_skip_and_stop_are_409_once_it_is_over(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice, [step(0)])
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.post(f"/sequences/enrollments/{enrollment['id']}/stop", headers=alice.headers)

    for action in ("skip", "stop"):
        response = await client.post(
            f"/sequences/enrollments/{enrollment['id']}/{action}", headers=alice.headers
        )
        assert response.status_code == 409


async def test_a_task_archived_by_hand_can_still_be_skipped_or_stopped(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.post(f"/tasks/{enrollment['current_task_id']}/archive", headers=alice.headers)

    current = await get_enrollment(client, alice, the_deal["id"])
    assert current["current_task_archived"] is True
    skipped = await client.post(
        f"/sequences/enrollments/{enrollment['id']}/skip", headers=alice.headers
    )
    assert skipped.status_code == 200
    assert skipped.json()["current_position"] == 2


# --- Ending ----------------------------------------------------------------


async def test_stop_ends_it_and_archives_the_open_task(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    response = await client.post(
        f"/sequences/enrollments/{enrollment['id']}/stop", headers=alice.headers
    )

    body = response.json()
    assert (body["status"], body["end_reason"]) == ("stopped", "manual")
    assert body["current_position"] is None
    assert body["ended_at"] is not None
    assert {s["status"] for s in body["steps"]} == {"cancelled"}
    task = await get_task(client, alice, enrollment["current_task_id"])
    assert task["archived_at"] is not None and task["done"] is False
    assert (await get_deal(client, alice, the_deal["id"]))["stage"] == "draft"


async def test_a_stopped_deal_can_start_again(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    first = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.post(f"/sequences/enrollments/{first['id']}/stop", headers=alice.headers)

    second = await enroll(client, alice, tpl["id"], the_deal["id"])

    assert second["id"] != first["id"]
    listed = await client.get(
        "/sequences/enrollments", params={"deal_id": the_deal["id"]}, headers=alice.headers
    )
    assert listed.json()["total"] == 2


async def test_a_reply_from_the_contact_ends_it_as_replied(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    await inbound(client, alice, contact_ids=[maria["id"]])

    ended = await get_enrollment(client, alice, the_deal["id"])
    assert (ended["status"], ended["end_reason"]) == ("replied", None)
    task = await get_task(client, alice, enrollment["current_task_id"])
    assert task["archived_at"] is not None


async def test_a_reply_linked_to_the_deal_ends_it(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await inbound(client, alice, deal_ids=[the_deal["id"]])

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "replied"


async def test_a_reply_from_the_organization_ends_it_when_the_deal_has_no_contact(
    client: AsyncClient, alice: Account
) -> None:
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME GmbH"})
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, organization_id=org["id"])
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await inbound(client, alice, organization_ids=[org["id"]])

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "replied"


async def test_an_organization_reply_is_not_enough_when_the_deal_has_a_contact(
    client: AsyncClient, alice: Account
) -> None:
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME GmbH"})
    maria = await contact(client, alice, organization_id=org["id"])
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria, organization_id=org["id"])
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await inbound(client, alice, organization_ids=[org["id"]])

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "active"


async def test_an_answer_from_another_contact_is_not_a_reply(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    other = await contact(client, alice, name="Someone Else")
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await inbound(client, alice, contact_ids=[other["id"]])

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "active"


@pytest.mark.parametrize(
    "fields",
    [
        {"occurred_at_delta": timedelta(days=-2)},  # before it started
        {"occurred_at_delta": timedelta(days=2), "done": False},  # planned
        {"direction": "outbound"},
        {"direction": "internal"},
    ],
    ids=["before-the-start", "planned", "outbound", "internal"],
)
async def test_interactions_that_are_not_a_reply_do_not_count(
    client: AsyncClient, alice: Account, fields: dict[str, Any]
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    await enroll(client, alice, tpl["id"], the_deal["id"])
    body: dict[str, Any] = {
        "kind": "email",
        "direction": "inbound",
        "subject": "Hello",
        "occurred_at": datetime.now(UTC).isoformat(),
        "done": True,
        "contact_ids": [maria["id"]],
    }
    fields = dict(fields)
    if (delta := fields.pop("occurred_at_delta", None)) is not None:
        body["occurred_at"] = (datetime.now(UTC) + delta).isoformat()
    body.update(fields)

    await create_resource(client, alice, "/interactions/", body)

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "active"


async def test_turning_an_entry_into_an_inbound_reply_on_save_counts(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    await enroll(client, alice, tpl["id"], the_deal["id"])
    mail = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "email",
            "direction": "outbound",
            "subject": "Hi",
            "occurred_at": datetime.now(UTC).isoformat(),
            "done": True,
            "contact_ids": [maria["id"]],
        },
    )
    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "active"

    # Turning an entry into an inbound reply on save counts, like logging one.
    await client.patch(
        f"/interactions/{mail['id']}", json={"direction": "inbound"}, headers=alice.headers
    )

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "replied"


async def test_an_agent_style_log_that_is_not_marked_done_still_counts(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await inbound(client, alice, contact_ids=[maria["id"]], done=False)

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "replied"


async def test_a_reply_logged_without_an_offset_ends_it_as_replied(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "email",
            "direction": "inbound",
            "subject": "Re: your letter",
            "occurred_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
            "done": False,
            "contact_ids": [maria["id"]],
        },
    )

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "replied"


async def test_a_stage_past_lead_ends_it_as_advanced(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    moved = await client.post(
        f"/deals/{the_deal['id']}/stage", json={"stage": "qualified"}, headers=alice.headers
    )
    assert moved.status_code == 200

    ended = await get_enrollment(client, alice, the_deal["id"])
    assert (ended["status"], ended["end_reason"]) == ("advanced", None)
    task = await get_task(client, alice, enrollment["current_task_id"])
    assert task["archived_at"] is not None


async def move_completing(
    client: AsyncClient, account: Account, deal_id: str, stage: str, task_id: str
) -> None:
    response = await client.post(
        f"/deals/{deal_id}/stage",
        json={"stage": stage, "complete_task_ids": [task_id]},
        headers=account.headers,
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("stage", "ended_as"), [("won", ("advanced", None)), ("lost", ("stopped", "lost"))]
)
async def test_a_step_completed_with_the_stage_move_counts_as_done(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
    stage: str,
    ended_as: tuple[str, str | None],
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    before = await task_count(session_factory)

    await move_completing(client, alice, the_deal["id"], stage, enrollment["current_task_id"])

    ended = await get_enrollment(client, alice, the_deal["id"])
    assert (ended["status"], ended["end_reason"]) == ended_as
    assert [s["status"] for s in ended["steps"]] == ["done", "cancelled"]
    task = await get_task(client, alice, enrollment["current_task_id"])
    assert task["done"] is True
    assert task["archived_at"] is None
    assert await task_count(session_factory) == before


async def test_winning_with_the_last_step_does_not_run_the_end_action(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice, [step(0)], end_action="lost")
    the_deal = await deal(client, alice, stage="lead")
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    await move_completing(client, alice, the_deal["id"], "won", enrollment["current_task_id"])

    assert (await get_deal(client, alice, the_deal["id"]))["stage"] == "won"


async def test_a_stage_change_through_patch_ends_it_too(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await client.patch(f"/deals/{the_deal['id']}", json={"stage": "won"}, headers=alice.headers)

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "advanced"


async def test_losing_the_deal_stops_it(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await client.post(
        f"/deals/{the_deal['id']}/stage", json={"stage": "lost"}, headers=alice.headers
    )

    ended = await get_enrollment(client, alice, the_deal["id"])
    assert (ended["status"], ended["end_reason"]) == ("stopped", "lost")


async def test_moving_from_draft_to_lead_keeps_it_running(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await client.post(
        f"/deals/{the_deal['id']}/stage", json={"stage": "lead"}, headers=alice.headers
    )

    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "active"


# --- The end of the sequence -----------------------------------------------


async def test_the_last_step_can_lose_the_deal(client: AsyncClient, alice: Account) -> None:
    tpl = await template(client, alice, [step(0)], end_action="lost", end_revisit_days=30)
    the_deal = await deal(client, alice, stage="lead")
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    done = await tick(client, alice, enrollment["current_task_id"])

    assert done["sequence"]["status"] == "completed"
    assert done["sequence"]["next_task"] is None
    assert done["sequence"]["deal_lost"] is True
    lost = await get_deal(client, alice, the_deal["id"])
    assert lost["stage"] == "lost"
    assert lost["lost_category"] == "no_response"
    revisit = datetime.now(ZoneInfo(settings.briefing_timezone)).date() + timedelta(days=30)
    assert lost["revisit_at"] == revisit.isoformat()
    ended = await get_enrollment(client, alice, the_deal["id"])
    assert (ended["status"], ended["end_reason"]) == ("completed", None)


async def test_the_end_action_none_leaves_the_deal_alone(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice, [step(0)], end_action="none")
    the_deal = await deal(client, alice, stage="lead")
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    done = await tick(client, alice, enrollment["current_task_id"])

    assert done["sequence"]["status"] == "completed"
    assert done["sequence"]["deal_lost"] is False
    assert (await get_deal(client, alice, the_deal["id"]))["stage"] == "lead"


async def test_skipping_the_last_step_runs_the_end_action(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice, [step(0)], end_action="lost")
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])

    response = await client.post(
        f"/sequences/enrollments/{enrollment['id']}/skip", headers=alice.headers
    )

    assert response.json()["status"] == "completed"
    assert (await get_deal(client, alice, the_deal["id"]))["stage"] == "lost"


# --- Running sequences are independent -------------------------------------


async def test_editing_or_deleting_the_template_does_not_change_a_running_sequence(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice, [step(0, title="Old one"), step(7, title="Old two")])
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.patch(
        f"/sequences/templates/{tpl['id']}",
        json={"name": "New", "steps": [step(1, title="New one")], "end_action": "lost"},
        headers=alice.headers,
    )

    first = await tick(client, alice, enrollment["current_task_id"])
    assert first["sequence"]["next_task"]["title"] == "Old two"
    assert first["sequence"]["template_name"] == "Letters"

    await client.delete(f"/sequences/templates/{tpl['id']}", headers=alice.headers)
    current = await get_enrollment(client, alice, the_deal["id"])
    assert current["sequence_template_id"] is None
    assert current["template_name"] == "Letters"
    assert current["end_action"] == "none"
    second = await tick(client, alice, current["current_task_id"])
    assert second["sequence"]["status"] == "completed"
    assert (await get_deal(client, alice, the_deal["id"]))["stage"] == "draft"


async def test_a_contact_merge_mid_run_moves_the_sequence_to_the_survivor(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await contact(client, alice, name="Maria Huber")
    duplicate = await contact(client, alice, name="M. Huber")
    tpl = await template(
        client, alice, [step(0, title="One {contact}"), step(1, title="Two {contact}")]
    )
    the_deal = await deal(client, alice, duplicate)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    merged = await client.post(
        f"/contacts/{survivor['id']}/merge",
        json={"duplicate_id": duplicate["id"]},
        headers=alice.headers,
    )
    assert merged.status_code == 200, merged.text

    done = await tick(client, alice, enrollment["current_task_id"])

    next_task = done["sequence"]["next_task"]
    assert next_task["title"] == "Two Maria Huber"
    assert next_task["contact_id"] == survivor["id"]


async def test_an_archived_deal_hides_the_enrollment_and_ends_it_on_the_next_tick(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.post(f"/deals/{the_deal['id']}/archive", headers=alice.headers)

    listed = await client.get("/sequences/enrollments", headers=alice.headers)
    assert listed.json()["items"] == []
    by_deal = await get_enrollment(client, alice, the_deal["id"])
    assert by_deal["status"] == "active"

    done = await tick(client, alice, enrollment["current_task_id"])

    assert done["sequence"]["status"] == "stopped"
    ended = await get_enrollment(client, alice, the_deal["id"])
    assert (ended["status"], ended["end_reason"]) == ("stopped", "deal_archived")


async def test_do_not_contact_set_mid_run_stops_it_at_the_next_step(
    client: AsyncClient, alice: Account
) -> None:
    maria = await contact(client, alice)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, maria)
    enrollment = await enroll(client, alice, tpl["id"], the_deal["id"])
    await client.patch(
        f"/contacts/{maria['id']}", json={"do_not_contact": True}, headers=alice.headers
    )

    done = await tick(client, alice, enrollment["current_task_id"])

    assert done["sequence"]["status"] == "stopped"
    ended = await get_enrollment(client, alice, the_deal["id"])
    assert ended["end_reason"] == "do_not_contact"


# --- Listing ---------------------------------------------------------------


async def test_the_list_is_ordered_by_step_and_filters_by_status(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice, [step(0), step(1), step(2)])
    first = await deal(client, alice, title="First")
    second = await deal(client, alice, title="Second")
    third = await deal(client, alice, title="Third")
    on_first = await enroll(client, alice, tpl["id"], first["id"])
    on_second = await enroll(client, alice, tpl["id"], second["id"])
    on_third = await enroll(client, alice, tpl["id"], third["id"])
    await tick(client, alice, on_second["current_task_id"])
    await tick(client, alice, on_third["current_task_id"])
    await tick(
        client,
        alice,
        (await get_enrollment(client, alice, third["id"]))["current_task_id"],
    )
    await client.post(f"/sequences/enrollments/{on_first['id']}/stop", headers=alice.headers)

    listed = await client.get(
        "/sequences/enrollments", params={"status": "active"}, headers=alice.headers
    )

    assert [(i["deal_title"], i["current_position"]) for i in listed.json()["items"]] == [
        ("Second", 2),
        ("Third", 3),
    ]
    stopped = await client.get(
        "/sequences/enrollments", params={"status": "stopped"}, headers=alice.headers
    )
    assert [i["deal_title"] for i in stopped.json()["items"]] == ["First"]


# --- From other places -----------------------------------------------------


async def test_logging_a_letter_can_start_a_sequence(client: AsyncClient, alice: Account) -> None:
    maria = await contact(client, alice)
    tpl = await template(
        client,
        alice,
        [
            step(0, "letter", "Send letter"),
            step(10, "linkedin_request", "Send request"),
        ],
    )
    the_deal = await deal(client, alice, maria)
    sent = datetime.now(UTC) - timedelta(days=1)

    await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "subject": "Letter to Maria",
            "occurred_at": sent.isoformat(),
            "done": True,
            "contact_ids": [maria["id"]],
            "deal_ids": [the_deal["id"]],
            "sequence_template_id": tpl["id"],
        },
    )

    enrollment = await get_enrollment(client, alice, the_deal["id"])
    assert [s["status"] for s in enrollment["steps"]] == ["done", "open"]
    # Step one was the letter just sent; step two counts from the day it went out.
    assert datetime.fromisoformat(enrollment["next_due"]) == follow_up_due(sent, 10)
    assert (await get_deal(client, alice, the_deal["id"]))["stage"] == "lead"


async def test_a_planned_letter_starts_with_its_own_step_still_open(
    client: AsyncClient, alice: Account
) -> None:
    tpl = await template(client, alice, [step(0, "letter", "Send letter"), step(3)])
    the_deal = await deal(client, alice)

    await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "subject": "Letter",
            "occurred_at": datetime.now(UTC).isoformat(),
            "done": False,
            "deal_ids": [the_deal["id"]],
            "sequence_template_id": tpl["id"],
        },
    )

    enrollment = await get_enrollment(client, alice, the_deal["id"])
    assert [s["status"] for s in enrollment["steps"]] == ["open", "pending"]


@pytest.mark.parametrize(
    "fields",
    [
        {"follow_up_days": 5},
        {"kind": "note"},
        {"kind": "call"},
        {"direction": "inbound"},
        {"deal_ids": []},
    ],
    ids=["with-follow-up", "note", "call", "inbound", "no-deal"],
)
async def test_a_sequence_on_a_log_entry_is_refused_where_it_makes_no_sense(
    client: AsyncClient, alice: Account, fields: dict[str, Any]
) -> None:
    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    body = {
        "kind": "letter",
        "subject": "Letter",
        "occurred_at": datetime.now(UTC).isoformat(),
        "done": True,
        "deal_ids": [the_deal["id"]],
        "sequence_template_id": tpl["id"],
        **fields,
    }

    response = await client.post("/interactions/", json=body, headers=alice.headers)

    assert response.status_code == 422, response.text


async def test_a_sequence_that_cannot_start_rolls_back_the_log_entry(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    tpl = await template(client, alice)
    running = await deal(client, alice)
    await enroll(client, alice, tpl["id"], running["id"])

    response = await client.post(
        "/interactions/",
        json={
            "kind": "letter",
            "subject": "Letter",
            "occurred_at": datetime.now(UTC).isoformat(),
            "done": True,
            "deal_ids": [running["id"]],
            "sequence_template_id": tpl["id"],
        },
        headers=alice.headers,
    )

    assert response.status_code == 409
    listed = await client.get("/interactions/", headers=alice.headers)
    assert listed.json()["total"] == 0


async def test_promoting_a_lead_can_start_a_sequence(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.models.lead import LeadCandidate

    tpl = await template(client, alice)
    async with session_factory() as session:
        lead = LeadCandidate(
            user_id=alice.id,
            company_name="Foo GmbH",
            source="WKO",
            collected_on=date(2026, 12, 1),
        )
        session.add(lead)
        await session.commit()
        lead_id = lead.id

    response = await client.post(
        f"/leads/{lead_id}/promote",
        json={"sequence_template_id": tpl["id"]},
        headers=alice.headers,
    )

    assert response.status_code == 201, response.text
    deal_id = response.json()["deal"]["id"]
    enrollment = await get_enrollment(client, alice, deal_id)
    assert enrollment["status"] == "active"
    assert enrollment["current_position"] == 1


async def test_promoting_with_a_foreign_template_promotes_nothing(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.models.deal import Deal
    from app.models.lead import LeadCandidate

    foreign = await template(client, bob)
    async with session_factory() as session:
        lead = LeadCandidate(
            user_id=alice.id,
            company_name="Foo GmbH",
            source="WKO",
            collected_on=date(2026, 12, 1),
        )
        session.add(lead)
        await session.commit()
        lead_id = lead.id

    response = await client.post(
        f"/leads/{lead_id}/promote",
        json={"sequence_template_id": foreign["id"]},
        headers=alice.headers,
    )

    assert response.status_code == 404
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Deal)) == 0


async def test_the_export_carries_templates_and_enrollments(
    client: AsyncClient, alice: Account
) -> None:
    import io
    import json
    import zipfile

    tpl = await template(client, alice)
    the_deal = await deal(client, alice)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    response = await client.get("/users/me/export", headers=alice.headers)

    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        templates = json.loads(archive.read("sequence_templates.json"))
        enrollments = json.loads(archive.read("sequence_enrollments.json"))
        counts = json.loads(archive.read("manifest.json"))["counts"]
    assert [t["id"] for t in templates] == [tpl["id"]]
    assert enrollments[0]["deal_id"] == the_deal["id"]
    assert len(enrollments[0]["steps"]) == 2
    assert counts["sequence_templates"] == 1 and counts["sequence_enrollments"] == 1
