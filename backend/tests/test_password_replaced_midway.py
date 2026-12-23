"""The account changes while a request is still checking the password (#245).

Verifying waits for the hash pool, so a password reset, or MFA being turned on,
can commit in between. Nothing the waiting request then does may outlive it.
"""

import asyncio
import threading
from collections.abc import Awaitable, Callable

import pyotp
import pytest
from fastapi.security import OAuth2PasswordRequestForm
from fastapi_users.db import SQLAlchemyUserDatabase
from fastapi_users.password import PasswordHelper
from httpx2 import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.sessions import open_session
from app.auth.users import User, UserManager
from app.routers import auth as auth_router
from tests.conftest import Account

NEW_PASSWORD = "a password set by the reset"


async def _login(client: AsyncClient, email: str, password: str) -> Response:
    return await client.post("/auth/jwt/login", data={"username": email, "password": password})


async def _reset(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
) -> None:
    async with session_factory() as session:
        manager = UserManager(SQLAlchemyUserDatabase(session, User))
        token = manager.password_token(await manager.get(account.id))
    response = await client.post(
        "/auth/reset-password", json={"token": token, "password": NEW_PASSWORD}
    )
    assert response.status_code == 200, response.text


async def _while_verifying(
    monkeypatch: pytest.MonkeyPatch,
    password: str,
    request: Awaitable[Response],
    meanwhile: Callable[[], Awaitable[None]],
    *,
    outdated: bool = False,
) -> Response:
    """Hold `request` in the check of `password`, run `meanwhile`, let it finish.

    `outdated` makes the check ask for a rehash, as after a change of parameters.
    """
    held, release = threading.Event(), threading.Event()
    real = PasswordHelper.verify_and_update

    def slow_verify(self: PasswordHelper, plain: str, hashed: str) -> tuple[bool, str | None]:
        verified, new_hash = real(self, plain, hashed)
        if plain == password:
            held.set()
            release.wait(10)
            if outdated:
                new_hash = self.hash(plain)
        return verified, new_hash

    monkeypatch.setattr(PasswordHelper, "verify_and_update", slow_verify)

    task = asyncio.ensure_future(request)
    try:
        assert await asyncio.to_thread(held.wait, 10)
        await meanwhile()
    finally:
        release.set()
    return await task


@pytest.mark.parametrize("outdated", [False, True])
async def test_a_login_overtaken_by_a_reset_opens_nothing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    outdated: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _while_verifying(
        monkeypatch,
        alice.password,
        _login(client, alice.email, alice.password),
        lambda: _reset(client, session_factory, alice),
        outdated=outdated,
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "LOGIN_BAD_CREDENTIALS"}
    assert (await _login(client, alice.email, alice.password)).status_code == 400
    assert (await _login(client, alice.email, NEW_PASSWORD)).status_code == 200


async def test_a_login_overtaken_by_mfa_being_turned_on_asks_for_a_code(
    client: AsyncClient,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = await client.post("/users/me/mfa/setup", headers=alice.headers)
    code = pyotp.TOTP(setup.json()["secret"]).now()
    loaded, release = asyncio.Event(), asyncio.Event()
    real = UserManager.authenticate

    # Held after the account is read, not in the hash pool: its one thread is
    # what the confirmation needs for its own password check.
    async def slow_authenticate(
        self: UserManager, credentials: OAuth2PasswordRequestForm
    ) -> User | None:
        user = await real(self, credentials)
        loaded.set()
        await release.wait()
        return user

    monkeypatch.setattr(UserManager, "authenticate", slow_authenticate)

    login = asyncio.create_task(_login(client, alice.email, alice.password))
    try:
        await asyncio.wait_for(loaded.wait(), 10)
        confirmed = await client.post(
            "/users/me/mfa/confirm",
            json={"password": alice.password, "code": code},
            headers=alice.headers,
        )
    finally:
        release.set()
    response = await login

    assert confirmed.status_code == 200, confirmed.text
    assert response.status_code == 200, response.text
    assert "refresh_token" not in response.json()
    # The challenge is for the setup just confirmed, so it can be completed.
    second = await client.post(
        "/auth/jwt/mfa",
        json={
            "mfa_token": response.json()["mfa_token"],
            "code": confirmed.json()["recovery_codes"][0],
        },
    )
    assert second.status_code == 200, second.text


async def test_a_reset_waits_for_a_session_being_opened_and_ends_it(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opening, release = asyncio.Event(), asyncio.Event()

    async def slow_open(db: AsyncSession, user_id: object) -> object:
        opening.set()
        await release.wait()
        return await open_session(db, user_id)  # type: ignore[arg-type]

    monkeypatch.setattr(auth_router, "open_session", slow_open)

    login = asyncio.create_task(_login(client, alice.email, alice.password))
    await asyncio.wait_for(opening.wait(), 10)
    reset = asyncio.create_task(_reset(client, session_factory, alice))
    done, _ = await asyncio.wait({reset}, timeout=0.5)
    release.set()
    response = await login
    await reset

    assert not done, "the reset must wait for the login's lock on the account"
    assert response.status_code == 200
    refresh = await client.post(
        "/auth/jwt/refresh", json={"refresh_token": response.json()["refresh_token"]}
    )
    assert refresh.status_code == 401


async def test_a_password_change_overtaken_by_a_reset_changes_nothing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _while_verifying(
        monkeypatch,
        alice.password,
        client.post(
            "/users/me/password",
            json={"old_password": alice.password, "new_password": "chosen by a stolen session"},
            headers=alice.headers,
        ),
        lambda: _reset(client, session_factory, alice),
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "INVALID_OLD_PASSWORD"}
    assert (await _login(client, alice.email, NEW_PASSWORD)).status_code == 200


async def test_mfa_setup_overtaken_by_a_reset_is_not_turned_on(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = await client.post("/users/me/mfa/setup", headers=alice.headers)
    code = pyotp.TOTP(setup.json()["secret"]).now()

    response = await _while_verifying(
        monkeypatch,
        alice.password,
        client.post(
            "/users/me/mfa/confirm",
            json={"password": alice.password, "code": code},
            headers=alice.headers,
        ),
        lambda: _reset(client, session_factory, alice),
    )

    assert response.status_code == 400
    async with session_factory() as session:
        user = await session.get(User, alice.id)
        assert user is not None and user.mfa_enabled_at is None
