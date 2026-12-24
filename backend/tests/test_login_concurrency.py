"""Sign-ins arriving together (#245)."""

import asyncio
import threading

import pytest
from fastapi_users.password import PasswordHelper
from httpx2 import AsyncClient, Response

from app.config import settings
from tests.conftest import Account


async def _login(client: AsyncClient, email: str, password: str) -> Response:
    return await client.post("/auth/jwt/login", data={"username": email, "password": password})


@pytest.mark.usefixtures("throttle_store")
async def test_a_burst_from_one_address_gets_only_its_budget(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "login_max_failures", 3)
    # One at a time: the test client shares one database session.
    hashing = threading.Event()
    real = PasswordHelper.hash

    def slow_hash(self: PasswordHelper, password: str) -> str:
        hashing.wait(0.2)
        return real(self, password)

    monkeypatch.setattr(PasswordHelper, "hash", slow_hash)

    responses = await asyncio.gather(
        *(_login(client, f"nobody{n}@example.com", "wrong password") for n in range(10))
    )

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [400] * 3 + [429] * 7


async def test_successful_logins_use_up_no_budget(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "login_max_failures", 2)

    for _ in range(4):
        assert (await _login(client, alice.email, alice.password)).status_code == 200


@pytest.mark.parametrize("known", [True, False])
async def test_login_hashes_off_the_event_loop(
    client: AsyncClient, alice: Account, known: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[int] = []
    for name in ("hash", "verify_and_update"):
        real = getattr(PasswordHelper, name)

        def spy(self: PasswordHelper, *args: str, _real: object = real) -> object:
            threads.append(threading.get_ident())
            return _real(self, *args)  # type: ignore[operator]

        monkeypatch.setattr(PasswordHelper, name, spy)

    await _login(client, alice.email if known else "nobody@example.com", "wrong password")

    assert threads and threading.get_ident() not in threads
