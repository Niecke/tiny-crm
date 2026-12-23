"""Turning the mail inbox on and off (#463). Filing is in test_inbound_mail.py."""

import hashlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.mail_inbox import MailInbox
from app.config import settings
from tests.conftest import Account, Outbox, create_resource
from tests.test_password_reset import NEW_PASSWORD, token_from

URL = "/users/me/mail-inbox"
DOMAIN = "inbox.example.com"
SECRET = "inbound-test-secret"

RunJobs = Callable[[], Awaitable[None]]


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "inbound_mail_domain", DOMAIN)
    monkeypatch.setattr(settings, "inbound_mail_secret", SECRET)


async def turn_on(client: AsyncClient, account: Account) -> dict[str, Any]:
    response = await client.post(URL, headers=account.headers)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def read(client: AsyncClient, account: Account) -> dict[str, Any]:
    response = await client.get(URL, headers=account.headers)
    assert response.status_code == 200, response.text
    status: dict[str, Any] = response.json()
    return status


async def rows(factory: async_sessionmaker[AsyncSession]) -> list[MailInbox]:
    async with factory() as session:
        return list((await session.scalars(select(MailInbox))).all())


async def test_the_inbox_is_off_until_turned_on(client: AsyncClient, alice: Account) -> None:
    assert await read(client, alice) == {
        "configured": True,
        "enabled": False,
        "senders": [],
        "created_at": None,
        "last_used_at": None,
        "forwarding": None,
    }


@pytest.mark.parametrize("unset", ["inbound_mail_domain", "inbound_mail_secret"])
async def test_without_configuration_no_address_is_made(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch, unset: str
) -> None:
    monkeypatch.setattr(settings, unset, None)

    assert (await read(client, alice))["configured"] is False
    response = await client.post(URL, headers=alice.headers)
    assert response.status_code == 503
    assert unset.upper() in response.json()["detail"]


async def test_the_address_is_shown_once_and_only_its_hash_is_stored(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    created = await turn_on(client, alice)
    token, domain = created["address"].split("@")
    assert domain == DOMAIN
    assert len(token) == 32
    assert token == token.lower()

    status = await client.get(URL, headers=alice.headers)
    assert status.json()["enabled"] is True
    assert status.json()["created_at"] == created["created_at"]
    assert token not in status.text

    [row] = await rows(session_factory)
    assert row.user_id == alice.id
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()


async def test_replacing_the_address_keeps_the_senders(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    first = await turn_on(client, alice)
    await client.patch(URL, json={"senders": ["me@work.example"]}, headers=alice.headers)

    second = await turn_on(client, alice)

    assert second["address"] != first["address"]
    assert (await read(client, alice))["senders"] == ["me@work.example"]
    assert len(await rows(session_factory)) == 1


async def test_senders_are_lower_cased_and_listed_once(client: AsyncClient, alice: Account) -> None:
    await turn_on(client, alice)

    response = await client.patch(
        URL,
        json={"senders": ["Me@Work.example", "me@work.example", "other@example.org"]},
        headers=alice.headers,
    )

    assert response.status_code == 200
    assert response.json()["senders"] == ["me@work.example", "other@example.org"]
    emptied = await client.patch(URL, json={"senders": []}, headers=alice.headers)
    assert emptied.json()["senders"] == []


@pytest.mark.parametrize(
    "senders", [["not-an-address"], [f"a{n}@example.com" for n in range(11)], None]
)
async def test_invalid_senders_are_refused(
    client: AsyncClient, alice: Account, senders: list[str] | None
) -> None:
    await turn_on(client, alice)

    response = await client.patch(URL, json={"senders": senders}, headers=alice.headers)

    assert response.status_code == 422
    assert (await read(client, alice))["senders"] == []


async def test_senders_of_an_inbox_that_is_off_cannot_be_set(
    client: AsyncClient, alice: Account
) -> None:
    response = await client.patch(URL, json={"senders": []}, headers=alice.headers)
    assert response.status_code == 404


async def test_turning_off(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await turn_on(client, alice)

    assert (await client.delete(URL, headers=alice.headers)).status_code == 204
    assert (await read(client, alice))["enabled"] is False
    assert await rows(session_factory) == []
    assert (await client.delete(URL, headers=alice.headers)).status_code == 204


async def test_users_manage_only_their_own(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await turn_on(client, alice)
    await client.patch(URL, json={"senders": ["me@work.example"]}, headers=alice.headers)

    assert (await read(client, bob))["enabled"] is False
    await client.delete(URL, headers=bob.headers)
    assert (await read(client, alice))["senders"] == ["me@work.example"]


async def confirmation_arrived(
    factory: async_sessionmaker[AsyncSession], account: Account, ago: timedelta
) -> None:
    async with factory() as session:
        await session.execute(
            update(MailInbox)
            .where(MailInbox.user_id == account.id)
            .values(
                forwarding_code="123456789",
                forwarding_link="https://mail.google.com/mail/vf-abc",
                forwarding_received_at=datetime.now(UTC) - ago,
            )
        )
        await session.commit()


async def test_a_forwarding_confirmation_is_shown_for_a_day(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await turn_on(client, alice)
    await confirmation_arrived(session_factory, alice, timedelta(hours=23))

    forwarding = (await read(client, alice))["forwarding"]
    assert forwarding["code"] == "123456789"
    assert forwarding["link"] == "https://mail.google.com/mail/vf-abc"
    assert datetime.fromisoformat(forwarding["received_at"]) < datetime.now(UTC)

    await confirmation_arrived(session_factory, alice, timedelta(hours=24, minutes=1))
    assert (await read(client, alice))["forwarding"] is None


@pytest.mark.parametrize("retire", ["replace", "off"])
async def test_replacing_or_turning_off_drops_the_confirmation(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    session_factory: async_sessionmaker[AsyncSession],
    retire: str,
) -> None:
    await turn_on(client, alice)
    await turn_on(client, bob)
    await confirmation_arrived(session_factory, alice, timedelta())
    assert (await read(client, bob))["forwarding"] is None

    if retire == "replace":
        await turn_on(client, alice)
    else:
        await client.delete(URL, headers=alice.headers)

    assert (await read(client, alice))["forwarding"] is None


async def test_management_needs_a_signed_in_session(client: AsyncClient, alice: Account) -> None:
    token = await create_resource(client, alice, "/users/me/api-tokens/", {"name": "agent"})
    for headers in ({}, {"Authorization": f"Bearer {token['token']}"}):
        assert (await client.get(URL, headers=headers)).status_code == 401
        assert (await client.post(URL, headers=headers)).status_code == 401
        assert (await client.patch(URL, json={"senders": []}, headers=headers)).status_code == 401
        assert (await client.delete(URL, headers=headers)).status_code == 401


async def test_a_password_reset_deletes_the_inbox(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    outbox: Outbox,
    run_jobs: RunJobs,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await turn_on(client, alice)
    await turn_on(client, bob)

    await client.post("/auth/forgot-password", json={"email": alice.email})
    await run_jobs()
    reset = await client.post(
        "/auth/reset-password",
        json={"token": token_from(outbox.sent[0]), "password": NEW_PASSWORD},
    )
    assert reset.status_code == 200

    assert [row.user_id for row in await rows(session_factory)] == [bob.id]
