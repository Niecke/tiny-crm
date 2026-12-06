"""GET /contacts/duplicates: the warning behind "possibly already a contact" (#141)."""

from typing import Any

from httpx2 import AsyncClient

from tests.conftest import Account, create_resource


async def _duplicates(client: AsyncClient, account: Account, **params: str) -> list[dict[str, Any]]:
    response = await client.get("/contacts/duplicates", params=params, headers=account.headers)
    assert response.status_code == 200, response.text
    found: list[dict[str, Any]] = response.json()
    return found


async def _names(client: AsyncClient, account: Account, **params: str) -> list[str]:
    return [c["name"] for c in await _duplicates(client, account, **params)]


async def test_an_email_matches_ignoring_case_and_spaces(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada", "email": "Ada@Example.com"})

    assert await _names(client, alice, email="  ada@EXAMPLE.com ") == ["Ada"]


async def test_the_secondary_email_matches_too(client: AsyncClient, alice: Account) -> None:
    await create_resource(
        client,
        alice,
        "/contacts/",
        {"name": "Ada", "email": "ada@work.example", "email_secondary": "ada@home.example"},
    )

    assert await _names(client, alice, email="ADA@home.example") == ["Ada"]


async def test_a_similar_name_matches_and_a_different_one_does_not(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await create_resource(client, alice, "/contacts/", {"name": "Grace Hopper"})

    for typed in ("Ada Lovelace", "Ada  Lovelace", "ada lovelace", "Ada Lovelac"):
        assert await _names(client, alice, name=typed) == ["Ada Lovelace"], typed
    assert await _names(client, alice, name="Ada Byron") == []
    assert await _names(client, alice, name="Charles Babbage") == []


async def test_email_matches_come_before_name_matches(client: AsyncClient, alice: Account) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await create_resource(
        client, alice, "/contacts/", {"name": "A. King", "email": "ada@example.com"}
    )

    assert await _names(client, alice, name="Ada Lovelace", email="ada@example.com") == [
        "A. King",
        "Ada Lovelace",
    ]


async def test_archived_contacts_and_the_excluded_one_are_left_out(
    client: AsyncClient, alice: Account
) -> None:
    archived = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    kept = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    response = await client.post(f"/contacts/{archived['id']}/archive", headers=alice.headers)
    assert response.status_code == 200

    assert [c["id"] for c in await _duplicates(client, alice, name="Ada Lovelace")] == [kept["id"]]
    assert await _duplicates(client, alice, name="Ada Lovelace", exclude_id=kept["id"]) == []


async def test_a_question_without_name_or_email_is_rejected(
    client: AsyncClient, alice: Account
) -> None:
    for params in ({}, {"name": "  ", "email": ""}):
        response = await client.get("/contacts/duplicates", params=params, headers=alice.headers)
        assert response.status_code == 422, params


async def test_a_duplicate_never_blocks_a_create(client: AsyncClient, alice: Account) -> None:
    payload = {"name": "Ada Lovelace", "email": "ada@example.com"}
    await create_resource(client, alice, "/contacts/", payload)
    await create_resource(client, alice, "/contacts/", payload)

    assert len(await _duplicates(client, alice, email="ada@example.com")) == 2
