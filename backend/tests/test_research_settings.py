"""AI research settings (#322): keys sealed, never returned, never redirected."""

import asyncio
import socket
from collections.abc import Callable
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.models import AiUsage
from app.models.research import ResearchSettings
from app.research_client import ResearchError, check_url
from tests.conftest import Account
from tests.fake_research import SETTINGS, FakeResearch, fake_research, research_key, set_up

__all__ = ["fake_research", "research_key"]

URL = "/research/settings"
TEST = "/research/settings/test"


async def stored(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> ResearchSettings | None:
    async with session_factory() as session:
        return await session.get(ResearchSettings, account.id)


async def test_nothing_is_set_up_at_first(client: AsyncClient, alice: Account) -> None:
    response = await client.get(URL, headers=alice.headers)

    assert response.status_code == 200
    assert response.json() == {
        "configured": False,
        "api_base_url": None,
        "model_name": None,
        "has_api_key": False,
        "search_provider": "none",
        "has_search_api_key": False,
    }


async def test_keys_are_sealed_and_never_returned(
    client: AsyncClient,
    alice: Account,
    research_key: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    saved = await client.put(URL, json=SETTINGS, headers=alice.headers)
    read = await client.get(URL, headers=alice.headers)

    for response in (saved, read):
        assert response.status_code == 200
        assert response.json()["has_api_key"] is True
        assert response.json()["has_search_api_key"] is True
        assert "secret" not in response.text
    row = await stored(session_factory, alice)
    assert row is not None and row.api_key_sealed is not None
    assert "secret" not in row.api_key_sealed + str(row.search_api_key_sealed)
    fernet = Fernet(research_key)
    assert fernet.decrypt(row.api_key_sealed).decode() == "sk-secret-llm"


async def test_a_key_is_kept_replaced_or_cleared(
    client: AsyncClient,
    alice: Account,
    research_key: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await set_up(client, alice)
    first = await stored(session_factory, alice)
    assert first is not None

    body = {k: v for k, v in SETTINGS.items() if k not in ("api_key", "search_api_key")}
    kept = await client.put(URL, json={**body, "model_name": "other"}, headers=alice.headers)
    assert kept.json()["model_name"] == "other"
    row = await stored(session_factory, alice)
    assert row is not None and row.api_key_sealed == first.api_key_sealed

    await set_up(client, alice, api_key="sk-new")
    row = await stored(session_factory, alice)
    assert row is not None and row.api_key_sealed is not None
    assert Fernet(research_key).decrypt(row.api_key_sealed).decode() == "sk-new"

    cleared = await client.put(
        URL, json={**body, "api_key": "", "search_provider": "none"}, headers=alice.headers
    )
    assert cleared.json()["has_api_key"] is False
    # Kept for switching the search back on.
    assert cleared.json()["has_search_api_key"] is True


async def test_tavily_needs_a_key(client: AsyncClient, alice: Account, research_key: str) -> None:
    response = await client.put(URL, json={**SETTINGS, "search_api_key": ""}, headers=alice.headers)

    assert response.status_code == 422


async def test_another_host_needs_the_key_again(
    client: AsyncClient, alice: Account, research_key: str
) -> None:
    await set_up(client, alice)
    body = {k: v for k, v in SETTINGS.items() if k != "api_key"}

    for url in ("https://evil.example.net/v1", "http://llm.example.com/v1"):
        response = await client.put(URL, json={**body, "api_base_url": url}, headers=alice.headers)
        assert response.status_code == 422, url
    read = await client.get(URL, headers=alice.headers)
    assert read.json()["api_base_url"] == SETTINGS["api_base_url"]

    same_host = {**body, "api_base_url": "https://llm.example.com/v2"}
    assert (await client.put(URL, json=same_host, headers=alice.headers)).status_code == 200
    with_key = {**SETTINGS, "api_base_url": "https://evil.example.net/v1"}
    assert (await client.put(URL, json=with_key, headers=alice.headers)).status_code == 200


@pytest.mark.parametrize("key", [None, "not-a-fernet-key"])
async def test_without_the_server_key_nothing_is_saved_or_tested(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch, key: str | None
) -> None:
    monkeypatch.setattr(settings, "research_encryption_key", key)
    run = {"target_type": "contact", "target_id": str(alice.id)}

    for response in (
        await client.put(URL, json=SETTINGS, headers=alice.headers),
        await client.post(TEST, headers=alice.headers),
        await client.post("/research/runs", json=run, headers=alice.headers),
    ):
        assert response.status_code == 503
        assert "RESEARCH_ENCRYPTION_KEY" in response.json()["detail"]


async def test_a_private_address_is_refused_unless_allowed(
    client: AsyncClient, alice: Account, research_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {**SETTINGS, "api_base_url": "https://127.0.0.1:11434/v1"}
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)
    assert (await client.put(URL, json=body, headers=alice.headers)).status_code == 422

    monkeypatch.setattr(settings, "research_allow_private_hosts", True)
    body["api_base_url"] = "http://localhost:11434/v1"
    assert (await client.put(URL, json=body, headers=alice.headers)).status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "http://93.184.216.34/v1",
        "https://10.0.0.5/v1",
        "https://169.254.169.254/latest",
        "https://[::1]/v1",
        "https://[::ffff:127.0.0.1]/v1",
        "https://[fd00::1]/v1",
        "https://user:pass@93.184.216.34/v1",
        "https://93.184.216.34/v1?x=1",
        "https://93.184.216.34/v1#x",
        "ftp://93.184.216.34/",
        "not a url",
        "https://",
    ],
)
async def test_urls_the_server_does_not_call(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)

    with pytest.raises(ResearchError):
        await check_url(url)


async def test_one_private_address_among_several_refuses_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)
    addresses = ["93.184.216.34"]

    async def resolve(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443)) for a in addresses]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    assert await check_url("https://llm.example.com/v1") == ["93.184.216.34"]

    addresses.append("192.168.1.10")
    with pytest.raises(ResearchError):
        await check_url("https://llm.example.com/v1")


async def test_the_name_resolved_is_the_name_connected_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)
    asked: list[str] = []

    async def resolve(host: str, *args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    assert await check_url("https://faß.example.com/v1") == ["93.184.216.34"]

    assert asked == ["xn--fa-hia.example.com"]


async def test_a_name_without_addresses_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "research_allow_private_hosts", False)

    async def resolve(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return []

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)

    with pytest.raises(ResearchError, match="could not be resolved"):
        await check_url("https://llm.example.com/v1")


async def test_removing_the_settings(
    client: AsyncClient,
    alice: Account,
    research_key: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await set_up(client, alice)

    assert (await client.delete(URL, headers=alice.headers)).status_code == 204
    assert await stored(session_factory, alice) is None
    assert (await client.delete(URL, headers=alice.headers)).status_code == 204


async def test_the_test_reports_both_providers(
    client: AsyncClient, alice: Account, fake_research: FakeResearch
) -> None:
    await set_up(client, alice)

    response = await client.post(TEST, headers=alice.headers)

    assert response.json() == {
        "llm": {"ok": True, "error": None},
        "search": {"ok": True, "error": None},
    }
    assert fake_research.built == [
        (SETTINGS["api_base_url"], "test-model", "sk-secret-llm", "tvly-secret-search")
    ]


@pytest.mark.parametrize("failing", ["llm", "search"])
async def test_the_test_reports_each_error_on_its_own(
    client: AsyncClient, alice: Account, fake_research: FakeResearch, failing: str
) -> None:
    setattr(fake_research, f"{failing}_error", ResearchError("refused the API key"))
    await set_up(client, alice)

    body = (await client.post(TEST, headers=alice.headers)).json()

    other = "search" if failing == "llm" else "llm"
    assert body[failing] == {"ok": False, "error": "refused the API key"}
    assert body[other]["ok"] is True


async def test_without_search_only_the_llm_is_tested(
    client: AsyncClient, alice: Account, fake_research: FakeResearch
) -> None:
    await set_up(client, alice, search_provider="none")

    assert (await client.post(TEST, headers=alice.headers)).json()["search"] is None
    assert fake_research.queries == []


async def test_a_key_sealed_under_another_server_key_is_reported(
    client: AsyncClient,
    alice: Account,
    fake_research: FakeResearch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await set_up(client, alice)
    monkeypatch.setattr(settings, "research_encryption_key", Fernet.generate_key().decode())

    body = (await client.post(TEST, headers=alice.headers)).json()

    assert body["llm"]["ok"] is False
    assert "enter it again" in body["llm"]["error"]


async def test_the_test_is_throttled(
    client: AsyncClient, alice: Account, fake_research: FakeResearch
) -> None:
    missing = await client.post(TEST, headers=alice.headers)
    assert missing.status_code == 409
    await set_up(client, alice)

    assert (await client.post(TEST, headers=alice.headers)).status_code == 200
    again = await client.post(TEST, headers=alice.headers)

    assert again.status_code == 429
    assert int(again.headers["Retry-After"]) > 0


async def test_the_time_of_a_failed_test_is_kept_until_a_good_one_or_a_save(
    client: AsyncClient,
    alice: Account,
    fake_research: FakeResearch,
    session_factory: async_sessionmaker[AsyncSession],
    later: Callable[[float], None],
) -> None:
    async def kept() -> tuple[bool, str | None]:
        async with session_factory() as session:
            row = await session.get(ResearchSettings, alice.id)
            assert row is not None
            return row.last_failed_at is not None, row.last_error

    await set_up(client, alice)
    fake_research.llm_error = ResearchError("refused the API key")
    await client.post(TEST, headers=alice.headers)
    assert await kept() == (True, "refused the API key")

    fake_research.llm_error = None
    later(61)
    await client.post(TEST, headers=alice.headers)
    assert await kept() == (False, None)

    fake_research.llm_error = ResearchError("refused the API key")
    later(61)
    await client.post(TEST, headers=alice.headers)
    await set_up(client, alice)
    assert await kept() == (False, None)


async def test_a_test_of_replaced_settings_does_not_mark_the_new_ones(
    client: AsyncClient,
    alice: Account,
    fake_research: FakeResearch,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await set_up(client, alice)

    async def replace_settings() -> None:
        await set_up(client, alice, model_name="another-model")

    fake_research.meanwhile = replace_settings
    fake_research.llm_error = ResearchError("refused the API key")

    body = (await client.post(TEST, headers=alice.headers)).json()

    assert body["llm"] == {"ok": False, "error": "refused the API key"}
    row = await stored(session_factory, alice)
    assert row is not None
    assert (row.last_failed_at, row.last_error) == (None, None)


@pytest.mark.parametrize("failing", [False, True])
async def test_a_connection_test_writes_one_usage_row(
    client: AsyncClient,
    alice: Account,
    fake_research: FakeResearch,
    session_factory: async_sessionmaker[AsyncSession],
    failing: bool,
) -> None:
    if failing:
        fake_research.llm_error = ResearchError("refused the API key")
    await set_up(client, alice)

    await client.post(TEST, headers=alice.headers)

    async with session_factory() as session:
        [row] = list(await session.scalars(select(AiUsage)))
    assert (row.user_id, row.feature, row.ref_type) == (alice.id, "research_test", None)
    assert (row.provider, row.status) == ("llm.example.com", "error" if failing else "ok")
