"""Per-account login backoff and reset-mail cooldown (#134), on both stores.

Where a test needs the clock to have moved, it moves the store's clock (`later`)
or drops the key, as its TTL would, instead of sleeping.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import pytest
import typer
from httpx2 import AsyncClient, Response

from app import cli, ratelimit_store
from app.auth.throttle import claim_login_attempt
from app.config import settings
from app.ratelimit_store import MemoryStore, RedisStore, Store, lock_seconds
from tests.conftest import Account, Outbox
from tests.test_password_reset import token_from

pytestmark = pytest.mark.usefixtures("throttle_store")

FREE = settings.login_backoff_free_failures

RunJobs = Callable[[], Awaitable[None]]


async def _forgot_password(client: AsyncClient, email: str, run_jobs: RunJobs) -> Response:
    """Ask for a reset mail and let the worker send what that queued."""
    response = await client.post("/auth/forgot-password", json={"email": email})
    await run_jobs()
    return response


async def _login(client: AsyncClient, email: str, password: str) -> Response:
    return await client.post("/auth/jwt/login", data={"username": email, "password": password})


async def _fail_until_locked(client: AsyncClient, email: str) -> None:
    """Spend the free failures and one more, which earns the first lock."""
    for _ in range(FREE + 1):
        response = await _login(client, email, "wrong password")
        assert response.status_code == 400


async def _keys(store: Store, kind: str = "") -> list[str]:
    """The stored keys of one kind, without the Redis prefix."""
    if isinstance(store, RedisStore):
        return [str(key).removeprefix("rl:") for key in await store.client.keys(f"rl:{kind}*")]
    assert isinstance(store, MemoryStore)
    return [key for key in store._entries if key.startswith(kind)]


async def _login_count(store: Store) -> int:
    """The failures counted for the one account that has any."""
    [key] = await _keys(store, "login:")
    if isinstance(store, RedisStore):
        return int(await store.client.hget(f"rl:{key}", "count") or 0)
    assert isinstance(store, MemoryStore)
    return store._entries[key].count


# Backoff schedule.


def test_the_first_failures_are_free() -> None:
    assert [lock_seconds(n) for n in range(FREE + 1)] == [0] * (FREE + 1)


def test_the_lock_doubles_and_is_capped() -> None:
    assert [lock_seconds(FREE + n) for n in range(1, 5)] == [2, 4, 8, 16]
    assert lock_seconds(FREE + 30) == settings.login_backoff_max_seconds
    assert lock_seconds(10**9) == settings.login_backoff_max_seconds


# Login.


async def test_a_locked_account_refuses_even_the_right_password(
    client: AsyncClient, alice: Account
) -> None:
    await _fail_until_locked(client, alice.email)

    response = await _login(client, alice.email, alice.password)
    assert response.status_code == 429
    assert 1 <= int(response.headers["Retry-After"]) <= lock_seconds(FREE + 1)


async def test_the_free_failures_do_not_lock(client: AsyncClient, alice: Account) -> None:
    for _ in range(FREE):
        await _login(client, alice.email, "wrong password")

    response = await _login(client, alice.email, alice.password)
    assert response.status_code == 200


async def test_an_unknown_address_is_locked_the_same_way(
    client: AsyncClient, alice: Account
) -> None:
    """Otherwise a 429 would tell a guesser that an address has an account."""
    await _fail_until_locked(client, "nobody@example.com")

    response = await _login(client, "nobody@example.com", "anything")
    assert response.status_code == 429


async def test_the_address_is_matched_case_insensitively(
    client: AsyncClient, alice: Account
) -> None:
    await _fail_until_locked(client, alice.email.upper())

    response = await _login(client, alice.email, alice.password)
    assert response.status_code == 429


async def test_accounts_do_not_share_a_lock(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await _fail_until_locked(client, alice.email)

    response = await _login(client, bob.email, bob.password)
    assert response.status_code == 200


async def test_the_lock_grows_with_each_failure_after_it_ends(
    client: AsyncClient, alice: Account, later: Callable[[float], None]
) -> None:
    await _fail_until_locked(client, alice.email)
    later(lock_seconds(FREE + 1))

    assert (await _login(client, alice.email, "wrong password")).status_code == 400

    response = await _login(client, alice.email, alice.password)
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > lock_seconds(FREE + 1)


async def test_attempts_while_locked_do_not_count(
    client: AsyncClient, alice: Account, throttle_store: Store
) -> None:
    await _fail_until_locked(client, alice.email)
    for _ in range(5):
        assert (await _login(client, alice.email, "wrong password")).status_code == 429

    assert await _login_count(throttle_store) == FREE + 1


async def test_attempts_while_locked_spend_the_address_budget(
    client: AsyncClient, alice: Account
) -> None:
    """A locked account is no free target: each refusal counts per address."""
    await _fail_until_locked(client, alice.email)
    for _ in range(settings.login_max_failures - (FREE + 1)):
        assert (await _login(client, alice.email, "wrong password")).status_code == 429

    # The address is now over its own budget, whichever account it names.
    response = await _login(client, "nobody@example.com", "anything")
    assert response.status_code == 429


async def test_a_successful_login_clears_the_count(
    client: AsyncClient,
    alice: Account,
    throttle_store: Store,
    later: Callable[[float], None],
) -> None:
    await _fail_until_locked(client, alice.email)
    later(lock_seconds(FREE + 1))

    assert (await _login(client, alice.email, alice.password)).status_code == 200
    assert await _keys(throttle_store, "login:") == []


async def test_a_quiet_day_starts_the_count_afresh(
    client: AsyncClient, alice: Account, later: Callable[[float], None]
) -> None:
    await _fail_until_locked(client, alice.email)
    later(settings.login_backoff_decay_seconds + 1)

    assert (await _login(client, alice.email, "wrong password")).status_code == 400

    assert (await _login(client, alice.email, alice.password)).status_code == 200


async def test_a_failure_is_forgotten_after_a_day(
    client: AsyncClient, throttle_store: Store
) -> None:
    await _login(client, "nobody@example.com", "wrong password")

    [key] = await _keys(throttle_store, "login:")
    decay = settings.login_backoff_decay_seconds
    if isinstance(throttle_store, RedisStore):
        assert decay - 5 <= await throttle_store.client.ttl(f"rl:{key}") <= decay
    else:
        assert isinstance(throttle_store, MemoryStore)
        left = throttle_store._entries[key].expires_at - ratelimit_store._now()
        assert decay - 5 <= left <= decay


async def test_signed_in_devices_keep_refreshing_while_locked(
    client: AsyncClient, alice: Account
) -> None:
    await _fail_until_locked(client, alice.email)

    response = await client.post("/auth/jwt/refresh", json={"refresh_token": alice.refresh_token})
    assert response.status_code == 200


async def test_the_address_is_not_stored(
    client: AsyncClient, alice: Account, throttle_store: Store
) -> None:
    await _login(client, alice.email, "wrong password")

    [key] = await _keys(throttle_store, "login:")
    assert "alice" not in "".join(await _keys(throttle_store))
    assert key.startswith("login:")


async def test_a_burst_gets_no_more_attempts_than_a_queue(
    alice: Account, throttle_store: Store
) -> None:
    """Arriving together must not let every request reach the password check."""
    results = await asyncio.gather(*(claim_login_attempt(alice.email) for _ in range(FREE + 10)))

    assert results.count(None) == FREE + 1
    assert await _login_count(throttle_store) == FREE + 1


async def test_a_password_reset_ends_the_lock(
    client: AsyncClient, alice: Account, outbox: Outbox, run_jobs: RunJobs
) -> None:
    await _fail_until_locked(client, alice.email)

    await _forgot_password(client, alice.email, run_jobs)
    [mail] = outbox.sent
    response = await client.post(
        "/auth/reset-password", json={"token": token_from(mail), "password": "a-fresh-secret"}
    )
    assert response.status_code == 200

    assert (await _login(client, alice.email, "a-fresh-secret")).status_code == 200


# Reset-mail cooldown.


async def test_a_second_reset_request_inside_the_cooldown_sends_nothing(
    client: AsyncClient, alice: Account, outbox: Outbox, run_jobs: RunJobs
) -> None:
    first = await _forgot_password(client, alice.email, run_jobs)
    second = await _forgot_password(client, alice.email, run_jobs)

    # The same answer both times: the cooldown is not observable from outside.
    assert first.status_code == second.status_code == 202
    assert len(outbox.sent) == 1


async def test_the_cooldown_ends(
    client: AsyncClient,
    alice: Account,
    outbox: Outbox,
    run_jobs: RunJobs,
    throttle_store: Store,
) -> None:
    await _forgot_password(client, alice.email, run_jobs)
    [key] = await _keys(throttle_store, "reset-mail:")
    # What the key's TTL does when the cooldown is over.
    await throttle_store.clear(key)

    await _forgot_password(client, alice.email, run_jobs)
    assert len(outbox.sent) == 2


async def test_a_failed_delivery_still_starts_the_cooldown(
    client: AsyncClient, alice: Account, outbox: Outbox, run_jobs: RunJobs
) -> None:
    outbox.fail = True
    response = await _forgot_password(client, alice.email, run_jobs)
    assert response.status_code == 202

    outbox.fail = False
    await _forgot_password(client, alice.email, run_jobs)
    assert outbox.sent == []


async def test_accounts_do_not_share_a_cooldown(
    client: AsyncClient, alice: Account, bob: Account, outbox: Outbox, run_jobs: RunJobs
) -> None:
    await client.post("/auth/forgot-password", json={"email": alice.email})
    await client.post("/auth/forgot-password", json={"email": bob.email})
    await run_jobs()

    assert [mail.to_address for mail in outbox.sent] == [alice.email, bob.email]


async def test_an_unknown_address_adds_no_key(
    client: AsyncClient, alice: Account, outbox: Outbox, throttle_store: Store
) -> None:
    response = await client.post("/auth/forgot-password", json={"email": "nobody@example.com"})

    assert response.status_code == 202
    assert await _keys(throttle_store, "reset-mail:") == []


# Operator CLI.


@pytest.fixture
def cli_redis(monkeypatch: pytest.MonkeyPatch, throttle_store: Store) -> None:
    """The CLI opens its own connection; here it gets the store under test."""

    @asynccontextmanager
    async def connected(url: str) -> AsyncIterator[None]:
        yield

    monkeypatch.setattr(settings, "redis_url", "redis://redis.invalid:6379/0")
    monkeypatch.setattr(cli, "redis_only_store", connected)


@pytest.mark.usefixtures("cli_redis")
async def test_unlock_ends_the_lock_and_the_cooldown(
    client: AsyncClient,
    alice: Account,
    outbox: Outbox,
    run_jobs: RunJobs,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _fail_until_locked(client, alice.email)
    await _forgot_password(client, alice.email, run_jobs)

    await cli._unlock(alice.email)

    assert "Cleared" in capsys.readouterr().out
    assert (await _login(client, alice.email, alice.password)).status_code == 200
    await _forgot_password(client, alice.email, run_jobs)
    assert len(outbox.sent) == 2


@pytest.mark.usefixtures("cli_redis")
async def test_unlock_says_when_there_is_nothing_to_clear(
    capsys: pytest.CaptureFixture[str],
) -> None:
    await cli._unlock("nobody@example.com")

    assert "Nothing to clear" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (None, "REDIS_URL is not set"),
        # Nothing listens on port 1.
        ("redis://127.0.0.1:1/0", "could not reach Redis"),
        ("not-a-url", "could not reach Redis"),
    ],
)
async def test_unlock_fails_when_it_cannot_reach_redis(
    url: str | None,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(settings, "redis_url", url)

    with pytest.raises(typer.Exit) as exit_info:
        await cli._unlock("alice@example.com")

    assert exit_info.value.exit_code == 1
    captured = capsys.readouterr()
    assert message in captured.err
    assert "Cleared" not in captured.out
