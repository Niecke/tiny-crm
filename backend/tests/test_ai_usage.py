"""What each AI request cost (#701): the record, the sums and who may see them."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import ai_usage
from app.ai_usage import AiCall, cost_of, month_start, recorded
from app.config import ModelPrice, settings
from app.models import AiUsage
from tests.conftest import Account

Sessions = async_sessionmaker[AsyncSession]

PRICE = ModelPrice(input=Decimal("2"), output=Decimal("10"), cached_input=Decimal("0.5"))


@pytest.fixture(autouse=True)
def prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ai_prices_eur", {"priced": PRICE})


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch, session_factory: Sessions) -> Sessions:
    monkeypatch.setattr(ai_usage, "_session_factory", session_factory)
    return session_factory


async def stored(sessions: Sessions) -> list[AiUsage]:
    async with sessions() as session:
        return list(await session.scalars(select(AiUsage).order_by(AiUsage.created_at)))


async def request(user_id: uuid.UUID | None, *, fail: BaseException | None = None) -> AiCall:
    async with recorded(
        user_id=user_id, feature="research", provider="llm.example.com", model="priced"
    ) as call:
        call.started()
        if fail is not None:
            raise fail
        call.report(1000, 100, 200, 40)
    return call


# --- The record ---------------------------------------------------------------


async def test_a_request_that_worked(database: Sessions, alice: Account) -> None:
    await request(alice.id)

    [row] = await stored(database)
    assert (row.user_id, row.feature, row.provider, row.model) == (
        alice.id,
        "research",
        "llm.example.com",
        "priced",
    )
    assert (row.input_tokens, row.cached_input_tokens) == (1000, 200)
    assert (row.output_tokens, row.reasoning_tokens) == (100, 40)
    assert (row.cost_eur, row.status) == (Decimal("0.002700"), "ok")
    assert row.duration_ms >= 0


@pytest.mark.parametrize("error", [RuntimeError("secret answer"), asyncio.CancelledError()])
async def test_a_request_that_failed_is_recorded_and_the_error_goes_on(
    database: Sessions, error: BaseException
) -> None:
    with pytest.raises(type(error)):
        await request(None, fail=error)

    [row] = await stored(database)
    assert (row.status, row.input_tokens, row.cost_eur) == ("error", None, None)


async def test_a_timeout(database: Sessions) -> None:
    with pytest.raises(TimeoutError):
        async with recorded(user_id=None, feature="research", provider="p", model="m") as call:
            call.started()
            call.timed_out()
            raise TimeoutError

    assert [row.status for row in await stored(database)] == ["timeout"]


async def test_nothing_sent_means_no_row(database: Sessions) -> None:
    with pytest.raises(RuntimeError):
        async with recorded(user_id=None, feature="research", provider="p", model="m"):
            raise RuntimeError("refused before sending")

    assert not await stored(database)


async def test_a_row_that_cannot_be_written_does_not_lose_the_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse() -> None:
        raise ConnectionError("password=hunter2")

    monkeypatch.setattr(ai_usage, "_session_factory", refuse)

    call = await request(None)

    assert call.output_tokens == 100
    [record] = [r for r in caplog.records if r.name == "app.ai_usage"]
    assert record.levelno == logging.ERROR
    assert "ConnectionError" in record.getMessage() and "hunter2" not in caplog.text


# --- The cost -----------------------------------------------------------------


def test_the_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cost_of("priced", 1000, 100, 200) == Decimal("0.002700")
    # 0.25 * 2 per million is 0.0000005: half a millionth is rounded up.
    half = ModelPrice(input=Decimal("0.5"), output=Decimal("0"))
    assert cost_of("priced", 1, 0, price=half) == Decimal("0.000001")
    # Without a cached price, cached input costs what other input does.
    assert cost_of("priced", 1000, 0, 1000, price=half) == Decimal("0.000500")
    assert cost_of("unknown", 1000, 100) is None
    assert cost_of("priced", None, 100) is None
    assert cost_of("priced", 1000, None) is None
    # A provider that claims more cached input than input cannot lower the cost.
    assert cost_of("priced", 10, 0, 1000) == Decimal("0.000005")


async def test_a_later_price_leaves_the_record_alone(
    database: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    await request(None)
    monkeypatch.setattr(settings, "ai_prices_eur", {})
    await request(None)

    assert [row.cost_eur for row in await stored(database)] == [Decimal("0.002700"), None]


def test_the_month_is_the_local_one() -> None:
    # Already January in Berlin.
    now = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    assert month_start(now) == datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Berlin"))
    assert month_start(now, 12) == datetime(2026, 1, 1, tzinfo=ZoneInfo("Europe/Berlin"))


# --- The pages ----------------------------------------------------------------


def row(user_id: uuid.UUID | None, **values: Any) -> AiUsage:
    defaults: dict[str, Any] = {
        "feature": "research",
        "provider": "llm.example.com",
        "model": "priced",
        "input_tokens": 100,
        "output_tokens": 10,
        "cost_eur": Decimal("0.000300"),
        "status": "ok",
        "duration_ms": 5,
    }
    return AiUsage(user_id=user_id, **{**defaults, **values})


async def add(sessions: Sessions, *rows: AiUsage) -> None:
    async with sessions() as session:
        session.add_all(rows)
        await session.commit()


NOTHING = {"input_tokens": None, "output_tokens": None, "cost_eur": None}


def totals(body: dict[str, Any]) -> tuple[Any, ...]:
    names = ("requests", "failed", "input_tokens", "output_tokens", "cost_eur", "unpriced")
    return tuple(body[name] for name in names)


async def test_the_months_add_up(
    client: AsyncClient, session_factory: Sessions, alice: Account, bob: Account, root: Account
) -> None:
    first = month_start(datetime.now(UTC))
    # 00:30 local time on the 1st, which in UTC is still the month before.
    early = first + timedelta(minutes=30)
    await add(
        session_factory,
        row(alice.id, created_at=early),
        row(alice.id, created_at=early, feature="business_card", provider="anthropic"),
        # Paid for and unusable: failed, priced.
        row(alice.id, created_at=early, status="error"),
        # A timeout has nothing to price: failed only.
        row(alice.id, created_at=early, status="timeout", **NOTHING),
        # No price for the model, and an answer without tokens.
        row(alice.id, created_at=early, model="other", cost_eur=None),
        row(alice.id, created_at=early, model="other", **NOTHING),
        row(alice.id, created_at=first - timedelta(minutes=30)),
        row(bob.id, created_at=early),
        row(None, created_at=early),
    )

    response = await client.get("/ai-usage", headers=alice.headers)
    assert response.status_code == 200, response.text
    now, before = response.json()

    assert now["month"] == f"{first:%Y-%m}"
    assert before["month"] == f"{first - timedelta(days=1):%Y-%m}"
    assert totals(now) == (6, 2, 400, 40, "0.000900", 2)
    assert totals(before) == (1, 0, 100, 10, "0.000300", 0)
    parts = {(p["feature"], p["provider"], p["model"]): totals(p) for p in now["by_model"]}
    assert parts == {
        ("business_card", "anthropic", "priced"): (1, 0, 100, 10, "0.000300", 0),
        ("research", "llm.example.com", "other"): (2, 0, 100, 10, None, 2),
        ("research", "llm.example.com", "priced"): (3, 2, 200, 20, "0.000600", 0),
    }
    assert "by_user" not in now

    response = await client.get("/admin/ai-usage", headers=root.headers)
    assert response.status_code == 200, response.text
    now = response.json()[0]
    assert totals(now) == (8, 2, 600, 60, "0.001500", 2)
    assert [(u["user_id"], u["name"], u["requests"]) for u in now["by_user"]] == [
        (str(alice.id), "alice@example.com", 6),
        (str(bob.id), "bob@example.com", 1),
        (None, None, 1),
    ]
    assert sum(u["requests"] for u in now["by_user"]) == now["requests"]
    assert sum(Decimal(u["cost_eur"]) for u in now["by_user"]) == Decimal(now["cost_eur"])


@pytest.mark.parametrize("path", ["/ai-usage", "/admin/ai-usage"])
async def test_how_many_months(
    client: AsyncClient, session_factory: Sessions, root: Account, path: str
) -> None:
    now = datetime.now(UTC)
    await add(
        session_factory,
        row(root.id, created_at=month_start(now)),
        row(root.id, created_at=month_start(now, 1)),
    )

    one = await client.get(path, params={"months": 1}, headers=root.headers)
    assert [m["month"] for m in one.json()] == [f"{month_start(now):%Y-%m}"]
    assert len((await client.get(path, headers=root.headers)).json()) == 2
    for months in (0, 25):
        response = await client.get(path, params={"months": months}, headers=root.headers)
        assert response.status_code == 422


async def test_who_may_see_what(
    client: AsyncClient, session_factory: Sessions, alice: Account, bob: Account, root: Account
) -> None:
    await add(session_factory, row(alice.id), row(None))

    assert (await client.get("/ai-usage", headers=bob.headers)).json() == []
    [mine] = (await client.get("/ai-usage", headers=alice.headers)).json()
    assert mine["requests"] == 1
    assert (await client.get("/ai-usage")).status_code == 401
    assert (await client.get("/admin/ai-usage")).status_code == 401
    assert (await client.get("/admin/ai-usage", headers=alice.headers)).status_code == 403
    assert (await client.get("/admin/ai-usage", headers=root.headers)).status_code == 200

    token = await client.post("/users/me/api-tokens/", json={"name": "agent"}, headers=root.headers)
    assert token.status_code == 201, token.text
    secret = token.json()["token"]
    for headers in ({"X-API-Key": secret}, {"Authorization": f"Bearer {secret}"}):
        for path in ("/ai-usage", "/admin/ai-usage"):
            assert (await client.get(path, headers=headers)).status_code == 401
