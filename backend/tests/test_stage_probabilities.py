"""Per-stage default probabilities (#120).

`Deal.probability` is typed by hand and mostly empty, so a weighted pipeline
over it alone is a sum over an arbitrary subset. Each stage in play gets a
default instead — recorded in the repo, changeable by the operator — that is
applied when a figure is computed and never written into the deal, so a typed
estimate stays distinguishable from a default.
"""

from typing import Any
from uuid import UUID

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Deal
from app.models.stage_probability import StageProbability
from tests.conftest import Account, create_resource

REPO_DEFAULTS = [
    {"stage": "lead", "probability": 10, "is_default": True, "repo_default": 10},
    {"stage": "qualified", "probability": 25, "is_default": True, "repo_default": 25},
    {"stage": "proposal", "probability": 50, "is_default": True, "repo_default": 50},
    {"stage": "negotiation", "probability": 75, "is_default": True, "repo_default": 75},
]


async def _get(client: AsyncClient, account: Account) -> list[dict[str, Any]]:
    response = await client.get("/deals/stage-probabilities", headers=account.headers)
    assert response.status_code == 200, response.text
    body: list[dict[str, Any]] = response.json()
    return body


async def _put(client: AsyncClient, account: Account, entries: list[dict[str, Any]]) -> Any:
    return await client.put("/deals/stage-probabilities", json=entries, headers=account.headers)


async def test_a_fresh_account_gets_the_repo_defaults_in_pipeline_order(
    client: AsyncClient, alice: Account
) -> None:
    assert await _get(client, alice) == REPO_DEFAULTS


async def test_saved_defaults_replace_the_repo_ones_stage_by_stage(
    client: AsyncClient, alice: Account
) -> None:
    response = await _put(
        client,
        alice,
        [{"stage": "lead", "probability": 5}, {"stage": "proposal", "probability": 60}],
    )
    assert response.status_code == 200, response.text

    expected = [
        {"stage": "lead", "probability": 5, "is_default": False, "repo_default": 10},
        {"stage": "qualified", "probability": 25, "is_default": True, "repo_default": 25},
        {"stage": "proposal", "probability": 60, "is_default": False, "repo_default": 50},
        {"stage": "negotiation", "probability": 75, "is_default": True, "repo_default": 75},
    ]
    assert response.json() == expected
    assert await _get(client, alice) == expected

    # Saving again overwrites rather than adding a second row.
    await _put(client, alice, [{"stage": "lead", "probability": 15}])
    assert (await _get(client, alice))[0] == {
        "stage": "lead",
        "probability": 15,
        "is_default": False,
        "repo_default": 10,
    }


async def test_a_stage_saved_at_its_repo_value_reads_as_unchanged(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # The settings page sends all four; only the one that differs is stored.
    every_stage = [{"stage": e["stage"], "probability": e["probability"]} for e in REPO_DEFAULTS]
    every_stage[0]["probability"] = 5
    saved = (await _put(client, alice, every_stage)).json()
    assert saved == [
        {**REPO_DEFAULTS[0], "probability": 5, "is_default": False},
        *REPO_DEFAULTS[1:],
    ]

    # Setting it back to the repo value removes the row, so it follows the repo again.
    every_stage[0]["probability"] = 10
    assert (await _put(client, alice, every_stage)).json() == REPO_DEFAULTS
    async with session_factory() as session:
        rows = await session.execute(
            select(StageProbability).where(StageProbability.user_id == alice.id)
        )
        assert rows.scalars().all() == []


@pytest.mark.parametrize(
    "entry",
    [
        {"stage": "draft", "probability": 5},
        {"stage": "won", "probability": 100},
        {"stage": "lead", "probability": 101},
        {"stage": "lead", "probability": -1},
    ],
    ids=["draft", "won", "above-100", "negative"],
)
async def test_only_stages_in_play_and_0_to_100_are_accepted(
    entry: dict[str, Any], client: AsyncClient, alice: Account
) -> None:
    assert (await _put(client, alice, [entry])).status_code == 422
    assert await _get(client, alice) == REPO_DEFAULTS


async def test_the_endpoints_need_a_login(client: AsyncClient) -> None:
    assert (await client.get("/deals/stage-probabilities")).status_code == 401
    assert (
        await client.put("/deals/stage-probabilities", json=[{"stage": "lead", "probability": 5}])
    ).status_code == 401


async def test_saving_a_default_writes_nothing_into_the_deals(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    deal = await create_resource(client, alice, "/deals/", {"title": "Untyped", "stage": "lead"})

    await _put(client, alice, [{"stage": "lead", "probability": 30}])

    async with session_factory() as session:
        row = await session.get(Deal, UUID(deal["id"]))
        assert row is not None
        assert row.probability is None
    read = (await client.get(f"/deals/{deal['id']}", headers=alice.headers)).json()
    assert read["probability"] is None
    assert read["effective_probability"] == 30
    assert read["probability_source"] == "stage_default"


async def test_a_deal_reads_back_with_its_effective_probability_and_where_it_came_from(
    client: AsyncClient, alice: Account
) -> None:
    defaulted = await create_resource(
        client, alice, "/deals/", {"title": "A", "stage": "qualified"}
    )
    typed = await create_resource(
        client, alice, "/deals/", {"title": "B", "stage": "qualified", "probability": 40}
    )
    draft = await create_resource(client, alice, "/deals/", {"title": "C", "stage": "draft"})
    won = await create_resource(client, alice, "/deals/", {"title": "D", "stage": "won"})

    # Create responses carry it already.
    assert (defaulted["effective_probability"], defaulted["probability_source"]) == (
        25,
        "stage_default",
    )
    assert (typed["effective_probability"], typed["probability_source"]) == (40, "typed")
    # A draft has not been sent: nobody can win it yet, so no default applies.
    assert (draft["effective_probability"], draft["probability_source"]) == (None, None)
    # Decided deals are pinned to 100/0, which reads as typed.
    assert (won["effective_probability"], won["probability_source"]) == (100, "typed")

    # So do the list, PATCH and the stage endpoint, with the saved default.
    await _put(client, alice, [{"stage": "qualified", "probability": 35}])
    listed = (await client.get("/deals/", headers=alice.headers)).json()["items"]
    by_title = {d["title"]: d for d in listed}
    assert by_title["A"]["effective_probability"] == 35
    assert by_title["B"]["effective_probability"] == 40
    assert by_title["C"]["effective_probability"] is None

    patched = await client.patch(
        f"/deals/{defaulted['id']}", json={"title": "A2"}, headers=alice.headers
    )
    assert patched.json()["effective_probability"] == 35
    moved = await client.post(
        f"/deals/{defaulted['id']}/stage", json={"stage": "negotiation"}, headers=alice.headers
    )
    assert (moved.json()["effective_probability"], moved.json()["probability_source"]) == (
        75,
        "stage_default",
    )


@pytest.mark.parametrize("decided", ["won", "lost"])
async def test_a_reopened_deal_drops_the_pinned_decision_for_its_stage_default(
    decided: str, client: AsyncClient, alice: Account
) -> None:
    deal = await create_resource(
        client,
        alice,
        "/deals/",
        {"title": "Back", "stage": "proposal", "fixed_value": "10000.00", "currency": "EUR"},
    )
    url = f"/deals/{deal['id']}/stage"
    await client.post(url, json={"stage": decided}, headers=alice.headers)
    reopened = await client.post(url, json={"stage": "negotiation"}, headers=alice.headers)
    assert reopened.status_code == 200, reopened.text

    body = reopened.json()
    assert body["probability"] is None
    assert (body["effective_probability"], body["probability_source"]) == (75, "stage_default")
    metrics = (await client.get("/metrics/dashboard", headers=alice.headers)).json()
    assert metrics["pipeline"]["weighted"][0]["value"] == "7500.00"
    assert metrics["pipeline"]["weighted"][0]["defaulted"] == 1


async def test_a_probability_sent_with_a_reopen_is_kept_as_typed(
    client: AsyncClient, alice: Account
) -> None:
    deal = await create_resource(client, alice, "/deals/", {"title": "Won", "stage": "won"})
    reopened = await client.patch(
        f"/deals/{deal['id']}",
        json={"stage": "proposal", "probability": 40},
        headers=alice.headers,
    )
    assert reopened.status_code == 200, reopened.text
    assert (reopened.json()["effective_probability"], reopened.json()["probability_source"]) == (
        40,
        "typed",
    )
