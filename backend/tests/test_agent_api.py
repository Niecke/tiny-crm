"""The agent API (#320): token authentication and the five read-only routes.

Token management is in test_api_tokens.py. Rows are built directly: the routes
under test only read, and some of what they must leave out (archived rows,
other tenants') is easiest to say as data.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.api_tokens import ApiToken
from app.auth.users import User
from app.main import app
from app.models import (
    Contact,
    Deal,
    DealStageEvent,
    Interaction,
    Organization,
    Profile,
    Project,
    Task,
)
from app.routers.briefing import current_time
from tests.conftest import Account

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 9, 4, 7, 0, tzinfo=BERLIN)
TOKENS = "/users/me/api-tokens/"


async def token_for(client: AsyncClient, account: Account) -> dict[str, str]:
    """A fresh API token for `account`, as a Bearer header."""
    response = await client.post(TOKENS, json={"name": "agent"}, headers=account.headers)
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture
async def alice_token(client: AsyncClient, alice: Account) -> dict[str, str]:
    return await token_for(client, alice)


@pytest.fixture
async def bob_token(client: AsyncClient, bob: Account) -> dict[str, str]:
    return await token_for(client, bob)


async def seed(session_factory: async_sessionmaker[AsyncSession], *rows: Any) -> None:
    async with session_factory() as session:
        session.add_all(rows)
        await session.commit()


def deal(account: Account, title: str, stage: str = "lead", **fields: Any) -> Deal:
    fields.setdefault("stage_changed_at", NOW - timedelta(days=3))
    return Deal(user_id=account.id, title=title, stage=stage, **fields)


# --- Authentication ----------------------------------------------------------

ROUTES = [
    "/v1/agent/search?q=anna",
    "/v1/agent/contacts/00000000-0000-0000-0000-000000000000",
    "/v1/agent/organizations/00000000-0000-0000-0000-000000000000",
    "/v1/agent/deals/open",
    "/v1/agent/deals/00000000-0000-0000-0000-000000000000",
    "/v1/agent/tasks/today",
    "/v1/agent/sequence-templates",
]


@pytest.mark.parametrize("path", ROUTES)
async def test_every_route_needs_a_token(client: AsyncClient, path: str) -> None:
    response = await client.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("path", ROUTES)
async def test_a_session_login_is_not_a_token(
    client: AsyncClient, alice: Account, path: str
) -> None:
    assert (await client.get(path, headers=alice.headers)).status_code == 401
    assert (await client.get(path, headers={"X-API-Key": "abc"})).status_code == 401


async def test_bearer_and_api_key_both_work(
    client: AsyncClient, alice_token: dict[str, str]
) -> None:
    raw = alice_token["Authorization"].removeprefix("Bearer ")
    assert (await client.get("/v1/agent/deals/open", headers=alice_token)).status_code == 200
    assert (await client.get("/v1/agent/deals/open", headers={"X-API-Key": raw})).status_code == 200


async def test_a_garbage_or_unknown_token_is_refused(client: AsyncClient) -> None:
    for value in ("tc_live_nope", "tc_live_", "Bearer", "x"):
        headers = {"Authorization": f"Bearer {value}"}
        assert (await client.get("/v1/agent/deals/open", headers=headers)).status_code == 401
        assert (
            await client.get("/v1/agent/deals/open", headers={"X-API-Key": value})
        ).status_code == 401


async def test_an_expired_token_is_refused(
    client: AsyncClient,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await session.execute(update(ApiToken).values(expires_at=datetime.now(UTC) - timedelta(1)))
        await session.commit()
    assert (await client.get("/v1/agent/deals/open", headers=alice_token)).status_code == 401


async def test_the_token_of_an_inactive_user_is_refused(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(User).where(User.id == alice.id).values(is_active=False)  # type: ignore[arg-type]
        )
        await session.commit()
    assert (await client.get("/v1/agent/deals/open", headers=alice_token)).status_code == 401


async def test_last_used_is_set_and_not_rewritten_within_a_minute(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def last_used() -> datetime | None:
        listed = (await client.get(TOKENS, headers=alice.headers)).json()
        value = listed[0]["last_used_at"]
        return datetime.fromisoformat(value) if value else None

    assert await last_used() is None
    await client.get("/v1/agent/deals/open", headers=alice_token)
    first = await last_used()
    assert first is not None

    await client.get("/v1/agent/deals/open", headers=alice_token)
    assert await last_used() == first

    # A minute and a bit later it is written again.
    async with session_factory() as session:
        await session.execute(update(ApiToken).values(last_used_at=first - timedelta(minutes=2)))
        await session.commit()
    await client.get("/v1/agent/deals/open", headers=alice_token)
    refreshed = await last_used()
    assert refreshed is not None and refreshed > first - timedelta(minutes=1)


# --- Search ------------------------------------------------------------------


async def test_search_finds_contacts_organizations_and_open_deals(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Acme GmbH")
    await seed(
        session_factory,
        org,
        Contact(user_id=alice.id, name="Anna Acme", job_title="CTO"),
        deal(alice, "Acme rollout", "proposal"),
        deal(alice, "Acme won deal", "won"),
        deal(alice, "Acme lost deal", "lost"),
        Contact(user_id=alice.id, name="Acme archived", archived_at=NOW),
        Organization(user_id=alice.id, name="Acme archived org", archived_at=NOW),
        deal(alice, "Acme archived deal", archived_at=NOW),
    )

    response = await client.get("/v1/agent/search", params={"q": "acme"}, headers=alice_token)

    assert response.status_code == 200
    body = response.json()
    assert body["q"] == "acme"
    assert [(h["type"], h["title"]) for h in body["hits"]] == [
        ("contact", "Anna Acme"),
        ("organization", "Acme GmbH"),
        ("deal", "Acme rollout"),
    ]
    # Compact: no nulls, no match excerpts or dates.
    assert set(body["hits"][1]) == {"type", "id", "title"}
    assert set(body["hits"][0]) == {"type", "id", "title", "subtitle"}


async def test_search_finds_the_callers_live_profiles(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    def profile(account: Account, name: str, **fields: Any) -> Profile:
        return Profile(user_id=account.id, name=name, recurrence_rule="monthly", **fields)

    await seed(
        session_factory,
        profile(alice, "Gulp listing", type="job_board"),
        profile(alice, "Gulp archived", archived_at=NOW),
        profile(bob, "Gulp of Bob"),
    )

    response = await client.get("/v1/agent/search", params={"q": "gulp"}, headers=alice_token)

    assert [(h["type"], h["title"], h["subtitle"]) for h in response.json()["hits"]] == [
        ("profile", "Gulp listing", "Job board")
    ]


async def test_search_finds_the_callers_live_projects(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    def project(account: Account, name: str, **fields: Any) -> Project:
        return Project(user_id=account.id, name=name, start_date=date(2026, 8, 1), **fields)

    await seed(
        session_factory,
        project(alice, "Lumios beta"),
        project(alice, "Lumios archived", archived_at=NOW),
        project(bob, "Lumios of Bob"),
    )

    response = await client.get("/v1/agent/search", params={"q": "lumios"}, headers=alice_token)

    assert [(h["type"], h["title"]) for h in response.json()["hits"]] == [
        ("project", "Lumios beta")
    ]


async def test_search_limit_applies_per_type(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed(session_factory, *(Contact(user_id=alice.id, name=f"Zed {i}") for i in range(4)))
    response = await client.get(
        "/v1/agent/search", params={"q": "zed", "limit": 2}, headers=alice_token
    )
    assert len(response.json()["hits"]) == 2


async def test_search_never_shows_another_tenants_rows(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    bob_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed(
        session_factory,
        Contact(user_id=alice.id, name="Secret Sam"),
        Organization(user_id=alice.id, name="Secret Inc"),
        deal(alice, "Secret deal"),
    )
    response = await client.get("/v1/agent/search", params={"q": "secret"}, headers=bob_token)
    assert response.json()["hits"] == []


@pytest.mark.parametrize("q", ["a", " a ", "", "a\x00b"])
async def test_search_refuses_a_query_it_cannot_run(
    client: AsyncClient, alice_token: dict[str, str], q: str
) -> None:
    response = await client.get("/v1/agent/search", params={"q": q}, headers=alice_token)
    assert response.status_code == 422


async def test_search_refuses_a_limit_over_the_cap(
    client: AsyncClient, alice_token: dict[str, str]
) -> None:
    response = await client.get(
        "/v1/agent/search", params={"q": "ab", "limit": 21}, headers=alice_token
    )
    assert response.status_code == 422


# --- Contacts ----------------------------------------------------------------


async def test_a_contact_comes_with_its_five_latest_interactions(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Acme GmbH")
    contact = Contact(
        user_id=alice.id,
        name="Anna Berger",
        job_title="CTO",
        organization=org,
        email="anna@acme.test",
        city="Wien",
        country="AT",
        tags=["vip"],
        notes="Met at the conference",
    )
    long_notes = "word  " * 100
    interactions = [
        Interaction(
            user_id=alice.id,
            subject=f"Call {n}",
            kind="call",
            occurred_at=NOW - timedelta(days=n),
            done=True,
            notes=long_notes if n == 1 else None,
            contacts=[contact],
        )
        for n in range(1, 8)
    ]
    other = Contact(user_id=alice.id, name="Someone else")
    await seed(
        session_factory,
        *interactions,
        Interaction(
            user_id=alice.id, subject="Not Anna", occurred_at=NOW, contacts=[other], done=True
        ),
        Interaction(
            user_id=alice.id,
            subject="Archived",
            occurred_at=NOW,
            contacts=[contact],
            archived_at=NOW,
        ),
    )

    response = await client.get(f"/v1/agent/contacts/{contact.id}", headers=alice_token)

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Anna Berger"
    assert body["organization"] == {"id": str(org.id), "name": "Acme GmbH"}
    assert body["tags"] == ["vip"]
    assert body["notes"] == "Met at the conference"
    assert "archived" not in body
    assert "phone" not in body  # unset fields are not sent
    recent = body["recent_interactions"]
    assert [i["subject"] for i in recent] == [f"Call {n}" for n in range(1, 6)]
    excerpt = recent[0]["notes_excerpt"]
    assert len(excerpt) <= 281 and excerpt.endswith("…")
    assert "  " not in excerpt
    assert "notes_excerpt" not in recent[1]


async def test_an_archived_contact_is_still_there_but_flagged(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact = Contact(user_id=alice.id, name="Old Friend", archived_at=NOW)
    await seed(session_factory, contact)
    body = (await client.get(f"/v1/agent/contacts/{contact.id}", headers=alice_token)).json()
    assert body["archived"] is True


async def test_another_tenants_contact_is_not_found(
    client: AsyncClient,
    alice: Account,
    bob_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact = Contact(user_id=alice.id, name="Anna")
    await seed(session_factory, contact)
    response = await client.get(f"/v1/agent/contacts/{contact.id}", headers=bob_token)
    assert response.status_code == 404


# --- Organizations -----------------------------------------------------------


async def test_an_organization_lists_its_people_deals_and_interactions(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(
        user_id=alice.id,
        name="Acme GmbH",
        domain="acme.test",
        industry="Tools",
        address="Hauptstraße 1, 1010 Wien",
    )
    beta = Contact(user_id=alice.id, name="Beta", job_title="CEO", organization=org)
    await seed(
        session_factory,
        org,
        beta,
        Contact(user_id=alice.id, name="Alpha", organization=org),
        Contact(user_id=alice.id, name="Archived", organization=org, archived_at=NOW),
        Contact(user_id=alice.id, name="Elsewhere"),
        deal(
            alice,
            "Open one",
            "negotiation",
            organization=org,
            contact=beta,
            fixed_value=Decimal("1200"),
            currency="CHF",
        ),
        deal(alice, "Unlinked one", "lead", organization=org, stage_changed_at=NOW - timedelta(5)),
        deal(alice, "Won one", "won", organization=org),
        deal(alice, "Archived one", "lead", organization=org, archived_at=NOW),
        Interaction(
            user_id=alice.id,
            subject="Kickoff",
            kind="meeting",
            occurred_at=NOW,
            done=True,
            organizations=[org],
        ),
    )

    response = await client.get(f"/v1/agent/organizations/{org.id}", headers=alice_token)

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Acme GmbH"
    assert body["domain"] == "acme.test"
    assert [c["name"] for c in body["contacts"]] == ["Alpha", "Beta"]
    assert body["contacts"][1]["job_title"] == "CEO"
    assert body["address"] == "Hauptstraße 1, 1010 Wien"
    assert [(d["title"], d["stage"]) for d in body["open_deals"]] == [
        ("Open one", "negotiation"),
        ("Unlinked one", "lead"),
    ]
    linked, unlinked = body["open_deals"]
    assert linked["contact_id"] == str(beta.id)
    assert linked["contact_name"] == "Beta"
    assert linked["currency"] == "CHF"
    assert Decimal(linked["expected_value"]) == Decimal("1200")
    assert unlinked == {
        "id": unlinked["id"],
        "title": "Unlinked one",
        "stage": "lead",
        "currency": "EUR",
    }
    assert [i["subject"] for i in body["recent_interactions"]] == ["Kickoff"]
    assert "email" not in body


async def test_an_empty_organization_sends_no_empty_lists(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Lonely")
    await seed(session_factory, org)
    body = (await client.get(f"/v1/agent/organizations/{org.id}", headers=alice_token)).json()
    assert "address" not in body
    assert body == {"id": str(org.id), "name": "Lonely"}


async def test_another_tenants_organization_is_not_found(
    client: AsyncClient,
    alice: Account,
    bob_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Acme")
    await seed(session_factory, org)
    response = await client.get(f"/v1/agent/organizations/{org.id}", headers=bob_token)
    assert response.status_code == 404


# --- Pipeline ----------------------------------------------------------------


@pytest.fixture
def pinned_clock() -> Callable[[datetime], None]:
    def pin(moment: datetime) -> None:
        app.dependency_overrides[current_time] = lambda: moment

    pin(NOW)
    return pin


async def test_the_pipeline_is_the_open_deals_with_totals_per_currency(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact = Contact(user_id=alice.id, name="Anna")
    org = Organization(user_id=alice.id, name="Acme")
    await seed(
        session_factory,
        contact,
        org,
        deal(alice, "Negotiating", "negotiation", fixed_value=Decimal("1000"), currency="EUR"),
        deal(
            alice,
            "Proposal",
            "proposal",
            fixed_value=Decimal("500.50"),
            currency="EUR",
            expected_close_date=NOW.date() + timedelta(days=10),
            probability=40,
            contact=contact,
            organization=org,
        ),
        deal(alice, "Dollar", "lead", fixed_value=Decimal("200"), currency="USD"),
        deal(alice, "Draft", "draft"),
        deal(alice, "Won", "won", fixed_value=Decimal("9999")),
        deal(alice, "Lost", "lost", fixed_value=Decimal("9999")),
        deal(alice, "Archived", "lead", fixed_value=Decimal("9999"), archived_at=NOW),
        deal(bob, "Bob's", "lead", fixed_value=Decimal("9999")),
    )

    response = await client.get("/v1/agent/deals/open", headers=alice_token)

    assert response.status_code == 200
    body = response.json()
    # Stage order: draft, lead, qualified, proposal, negotiation.
    assert [d["title"] for d in body["deals"]] == ["Draft", "Dollar", "Proposal", "Negotiating"]
    assert Decimal(body["totals"]["EUR"]) == Decimal("1500.50")
    assert Decimal(body["totals"]["USD"]) == Decimal("200")
    assert "truncated" not in body
    proposal = body["deals"][2]
    assert proposal["contact_id"] == str(contact.id)
    assert proposal["contact_name"] == "Anna"
    assert proposal["organization_id"] == str(org.id)
    assert proposal["organization_name"] == "Acme"
    for unlinked in body["deals"][0], body["deals"][1], body["deals"][3]:
        assert not {"contact_id", "contact_name", "organization_id", "organization_name"} & set(
            unlinked
        )
    assert proposal["probability"] == 40
    assert proposal["days_in_stage"] == 3
    assert "probability" not in body["deals"][0]


async def test_the_pipeline_is_truncated_after_200_deals(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed(session_factory, *(deal(alice, f"Deal {i}") for i in range(201)))
    body = (await client.get("/v1/agent/deals/open", headers=alice_token)).json()
    assert len(body["deals"]) == 200
    assert body["truncated"] is True


async def test_an_empty_pipeline(client: AsyncClient, alice_token: dict[str, str]) -> None:
    body = (await client.get("/v1/agent/deals/open", headers=alice_token)).json()
    assert body == {"deals": [], "totals": {}}


# --- One deal ----------------------------------------------------------------


async def test_a_deal_comes_with_its_links_and_stage_moves(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact = Contact(user_id=alice.id, name="Anna")
    org = Organization(user_id=alice.id, name="Acme")
    the_deal = deal(
        alice,
        "Platform rebuild",
        "proposal",
        value_type="rate_based",
        rate=Decimal("800"),
        rate_unit="day",
        estimated_volume=Decimal("20"),
        volume_unit="day",
        currency="EUR",
        probability=50,
        expected_close_date=NOW.date() + timedelta(days=14),
        contact=contact,
        organization=org,
        notes="word  " * 100,
    )
    await seed(session_factory, contact, org, the_deal)
    await seed(
        session_factory,
        DealStageEvent(
            deal_id=the_deal.id, from_stage=None, to_stage="lead", changed_at=NOW - timedelta(10)
        ),
        DealStageEvent(
            deal_id=the_deal.id,
            from_stage="lead",
            to_stage="proposal",
            changed_at=NOW - timedelta(3),
        ),
    )

    response = await client.get(f"/v1/agent/deals/{the_deal.id}", headers=alice_token)

    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Platform rebuild"
    assert body["stage"] == "proposal"
    assert body["value_type"] == "rate_based"
    assert Decimal(body["rate"]) == Decimal("800")
    assert body["rate_unit"] == "day"
    assert Decimal(body["expected_value"]) == Decimal("16000")
    assert body["probability"] == 50
    assert body["days_in_stage"] == 3
    assert body["contact"] == {"id": str(contact.id), "name": "Anna"}
    assert body["organization"] == {"id": str(org.id), "name": "Acme"}
    assert [(e.get("from_stage"), e["to_stage"]) for e in body["stage_events"]] == [
        ("lead", "proposal"),
        (None, "lead"),
    ]
    assert "from_stage" not in body["stage_events"][1]
    assert len(body["notes"]) <= 281 and body["notes"].endswith("…")
    assert "archived" not in body
    assert "fixed_value" not in body


async def test_a_lost_deal_can_be_read(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    the_deal = deal(alice, "Gone", "lost", lost_reason="Budget cut", closed_at=NOW)
    await seed(session_factory, the_deal)
    body = (await client.get(f"/v1/agent/deals/{the_deal.id}", headers=alice_token)).json()
    assert body["stage"] == "lost"
    assert body["lost_reason"] == "Budget cut"
    assert datetime.fromisoformat(body["closed_at"]) == NOW


async def test_an_archived_deal_is_still_there_but_flagged(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    the_deal = deal(alice, "Shelved", archived_at=NOW)
    await seed(session_factory, the_deal)
    body = (await client.get(f"/v1/agent/deals/{the_deal.id}", headers=alice_token)).json()
    assert body["archived"] is True


async def test_another_tenants_deal_is_not_found(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    bob_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    the_deal = deal(alice, "Alice's")
    await seed(session_factory, the_deal)
    response = await client.get(f"/v1/agent/deals/{the_deal.id}", headers=bob_token)
    assert response.status_code == 404
    unknown = "/v1/agent/deals/00000000-0000-0000-0000-000000000000"
    assert (await client.get(unknown, headers=alice_token)).status_code == 404


async def test_a_deal_without_links_sends_no_nulls(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    the_deal = deal(alice, "Bare")
    await seed(session_factory, the_deal)
    body = (await client.get(f"/v1/agent/deals/{the_deal.id}", headers=alice_token)).json()
    assert not {"contact", "organization", "notes", "stage_events", "archived"} & set(body)
    assert None not in body.values()


# --- Tasks -------------------------------------------------------------------


def task(account: Account, title: str, due: datetime | None, **fields: Any) -> Task:
    fields.setdefault("priority", 0)
    fields.setdefault("done", False)
    return Task(user_id=account.id, title=title, due_date=due, **fields)


async def test_tasks_split_into_overdue_and_today(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact = Contact(user_id=alice.id, name="Anna")
    await seed(
        session_factory,
        contact,
        task(alice, "Slipped", NOW - timedelta(days=2), priority=2, contact=contact),
        task(alice, "Due tonight", datetime(2026, 9, 4, 23, 59, tzinfo=BERLIN)),
        task(alice, "Tomorrow", datetime(2026, 9, 5, 9, 0, tzinfo=BERLIN)),
        task(alice, "Undated", None),
        task(alice, "Done", NOW - timedelta(days=2), done=True),
        task(alice, "Archived", NOW - timedelta(days=2), archived_at=NOW),
        task(bob, "Bob's", NOW - timedelta(days=2)),
    )

    response = await client.get("/v1/agent/tasks/today", headers=alice_token)

    assert response.status_code == 200
    body = response.json()
    assert body["date"] == "2026-09-04"
    assert body["timezone"] == "Europe/Berlin"
    assert [t["title"] for t in body["overdue"]] == ["Slipped"]
    assert body["overdue"][0]["days_late"] == 2
    assert body["overdue"][0]["contact_name"] == "Anna"
    assert body["overdue"][0]["contact_id"] == str(contact.id)
    assert "deal_id" not in body["overdue"][0]
    assert body["overdue"][0]["priority"] == 2
    assert [t["title"] for t in body["today"]] == ["Due tonight"]
    assert "days_late" not in body["today"][0]


async def test_the_day_follows_the_pinned_clock(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed(session_factory, task(alice, "Tomorrow", datetime(2026, 9, 5, 9, 0, tzinfo=BERLIN)))
    pinned_clock(datetime(2026, 9, 5, 7, 0, tzinfo=BERLIN))
    body = (await client.get("/v1/agent/tasks/today", headers=alice_token)).json()
    assert body["date"] == "2026-09-05"
    assert [t["title"] for t in body["today"]] == ["Tomorrow"]


async def test_planned_meetings_do_not_crowd_out_past_activity(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    pinned_clock: Callable[[datetime], None],
) -> None:
    pinned_clock(NOW)
    contact = Contact(user_id=alice.id, name="Anna Berger", notes="word " * 200)
    await seed(
        session_factory,
        *[
            Interaction(
                user_id=alice.id,
                subject=f"Planned {n}",
                kind="meeting",
                occurred_at=NOW + timedelta(days=n),
                done=False,
                contacts=[contact],
            )
            for n in range(1, 7)
        ],
        Interaction(
            user_id=alice.id,
            subject="Last call",
            kind="call",
            occurred_at=NOW - timedelta(days=1),
            done=True,
            contacts=[contact],
        ),
    )

    body = (await client.get(f"/v1/agent/contacts/{contact.id}", headers=alice_token)).json()

    assert [i["subject"] for i in body["recent_interactions"]] == ["Last call"]
    assert len(body["notes"]) < 400
    assert body["notes"].endswith("…")


async def test_a_proposing_token_can_still_read(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        TOKENS, json={"name": "agent", "scopes": ["read", "propose"]}, headers=alice.headers
    )
    bearer = {"Authorization": f"Bearer {response.json()['token']}"}
    assert (await client.get("/v1/agent/tasks/today", headers=bearer)).status_code == 200


# --- Open tasks on contact, organization and deal (#521) ----------------------

DAYS = timedelta(days=1)


def titles(body: dict[str, Any]) -> list[str]:
    return [t["title"] for t in body.get("open_tasks", [])]


async def test_a_contact_lists_its_open_tasks_whatever_the_due_date(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    anna = Contact(user_id=alice.id, name="Anna")
    other = Contact(user_id=alice.id, name="Other")
    proposal = deal(alice, "Proposal", contact=anna)
    await seed(
        session_factory,
        task(alice, "Undated", None, contact=anna),
        task(alice, "Via deal", NOW + 9 * DAYS, deal=proposal),
        task(alice, "Future", NOW + 24 * DAYS, contact=anna),
        task(alice, "Overdue", NOW - 2 * DAYS, contact=anna, priority=2),
        task(alice, "Done", NOW + DAYS, contact=anna, done=True),
        task(alice, "Archived", NOW + DAYS, contact=anna, archived_at=NOW),
        task(alice, "Someone else's", NOW + DAYS, contact=other),
        task(bob, "Bob's", NOW + DAYS),
    )

    body = (await client.get(f"/v1/agent/contacts/{anna.id}", headers=alice_token)).json()

    assert titles(body) == ["Overdue", "Via deal", "Future", "Undated"]
    overdue, via_deal, future, undated = body["open_tasks"]
    assert overdue["days_late"] == 2
    assert overdue["priority"] == 2
    assert overdue["contact_id"] == str(anna.id)
    assert overdue["contact_name"] == "Anna"
    assert "deal_id" not in overdue
    assert via_deal["deal_id"] == str(proposal.id)
    assert via_deal["deal_title"] == "Proposal"
    assert "days_late" not in future
    assert "due_date" not in undated
    assert "days_late" not in undated
    assert "open_tasks_truncated" not in body


async def test_a_task_on_the_contact_and_their_deal_is_listed_once(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    anna = Contact(user_id=alice.id, name="Anna")
    proposal = deal(alice, "Proposal", contact=anna)
    await seed(session_factory, task(alice, "Both", NOW + DAYS, contact=anna, deal=proposal))

    body = (await client.get(f"/v1/agent/contacts/{anna.id}", headers=alice_token)).json()

    assert titles(body) == ["Both"]


async def test_an_organization_lists_tasks_of_its_people_and_deals(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Acme")
    beta = Contact(user_id=alice.id, name="Beta", organization=org)
    stranger = Contact(user_id=alice.id, name="Stranger")
    await seed(
        session_factory,
        task(alice, "Person", NOW + 1 * DAYS, contact=beta),
        task(alice, "Org deal", NOW + 2 * DAYS, deal=deal(alice, "D1", organization=org)),
        task(alice, "People's deal", NOW + 3 * DAYS, deal=deal(alice, "D2", contact=beta)),
        task(alice, "Unrelated", NOW + 4 * DAYS, contact=stranger),
        task(alice, "Plain", NOW + 5 * DAYS),
    )

    body = (await client.get(f"/v1/agent/organizations/{org.id}", headers=alice_token)).json()

    assert titles(body) == ["Person", "Org deal", "People's deal"]


async def test_an_organization_keeps_tasks_of_won_deals_and_archived_people(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Acme")
    gone = Contact(user_id=alice.id, name="Gone", organization=org, archived_at=NOW)
    won = deal(alice, "Won", "won", organization=org)
    await seed(
        session_factory,
        task(alice, "On archived person", NOW + DAYS, contact=gone),
        task(alice, "On won deal", NOW + 2 * DAYS, deal=won),
    )

    body = (await client.get(f"/v1/agent/organizations/{org.id}", headers=alice_token)).json()

    assert titles(body) == ["On archived person", "On won deal"]


async def test_a_deal_lists_its_open_tasks(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal = deal(alice, "Proposal")
    other = deal(alice, "Other")
    await seed(
        session_factory,
        task(alice, "Future", NOW + 20 * DAYS, deal=proposal),
        task(alice, "Done", NOW + DAYS, deal=proposal, done=True),
        task(alice, "Other deal's", NOW + DAYS, deal=other),
    )

    body = (await client.get(f"/v1/agent/deals/{proposal.id}", headers=alice_token)).json()

    assert titles(body) == ["Future"]
    assert body["open_tasks"][0]["deal_id"] == str(proposal.id)
    assert "days_late" not in body["open_tasks"][0]


async def test_open_tasks_are_capped_at_twenty(
    client: AsyncClient,
    alice: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    anna = Contact(user_id=alice.id, name="Anna")
    await seed(
        session_factory,
        *(task(alice, f"T{i:02}", NOW + (i + 1) * DAYS, contact=anna) for i in range(20)),
    )
    url = f"/v1/agent/contacts/{anna.id}"

    exact = (await client.get(url, headers=alice_token)).json()
    assert len(exact["open_tasks"]) == 20
    assert "open_tasks_truncated" not in exact

    await seed(session_factory, task(alice, "T20", NOW + 30 * DAYS, contact=anna))
    more = (await client.get(url, headers=alice_token)).json()
    assert len(more["open_tasks"]) == 20
    assert more["open_tasks"][-1]["title"] == "T19"
    assert more["open_tasks_truncated"] is True


async def test_another_tenants_tasks_never_show_as_open_tasks(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
    pinned_clock: Callable[[datetime], None],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = Organization(user_id=alice.id, name="Acme")
    anna = Contact(user_id=alice.id, name="Anna", organization=org)
    proposal = deal(alice, "Proposal", contact=anna, organization=org)
    # The API refuses these links; as rows they stand for a bug or a bad import.
    await seed(
        session_factory,
        task(bob, "Bob on contact", NOW + DAYS, contact=anna),
        task(bob, "Bob on deal", NOW + DAYS, deal=proposal),
    )

    for path in (
        f"/v1/agent/contacts/{anna.id}",
        f"/v1/agent/organizations/{org.id}",
        f"/v1/agent/deals/{proposal.id}",
    ):
        body = (await client.get(path, headers=alice_token)).json()
        assert "open_tasks" not in body, path


async def test_the_agent_can_list_the_operators_sequence_templates(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    alice_token: dict[str, str],
) -> None:
    body = {
        "name": "Letters",
        "steps": [
            {
                "offset_days": 0,
                "channel": "letter",
                "title": "Send letter to {contact}",
                "note": None,
                "only_if_previous_done": False,
            },
            {
                "offset_days": 3,
                "channel": "linkedin_message",
                "title": "Message {contact}",
                "note": "Short",
                "only_if_previous_done": True,
            },
        ],
        "end_action": "lost",
    }
    mine = await client.post("/sequences/templates", json=body, headers=alice.headers)
    await client.post("/sequences/templates", json={**body, "name": "Theirs"}, headers=bob.headers)

    response = await client.get("/v1/agent/sequence-templates", headers=alice_token)

    assert response.status_code == 200, response.text
    [template] = response.json()["templates"]
    assert template["id"] == mine.json()["id"]
    assert template["name"] == "Letters"
    assert template["end_action"] == "lost"
    # Nothing that is empty or false is sent.
    assert template["steps"] == [
        {"offset_days": 0, "channel": "letter", "title": "Send letter to {contact}"},
        {
            "offset_days": 3,
            "channel": "linkedin_message",
            "title": "Message {contact}",
            "note": "Short",
            "only_if_previous_done": True,
        },
    ]
