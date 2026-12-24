"""The rate-limit store (#245): every operation on both implementations, what
Redis keeps, and what happens while Redis is away."""

import asyncio
import logging
import threading
import time
from collections.abc import Callable

import pytest
from fakeredis import FakeServer, TcpFakeServer
from redis.asyncio import BlockingConnectionPool

from app import ratelimit_store
from app.config import Environment, settings
from app.ratelimit_store import (
    FallbackStore,
    MemoryStore,
    RedisStore,
    Store,
    get_store,
    lock_seconds,
    shared_store,
)
from tests.conftest import fake_redis_store

FREE = settings.login_backoff_free_failures


async def test_hit_counts_a_fixed_window(throttle_store: Store) -> None:
    assert [await throttle_store.hit("k", 3, 60) for _ in range(3)] == [None] * 3

    wait = await throttle_store.hit("k", 3, 60)

    assert wait is not None and 58 <= wait <= 60
    assert await throttle_store.hit("other", 3, 60) is None


async def test_a_window_ends(later: Callable[[float], None]) -> None:
    store = MemoryStore()
    await store.hit("k", 1, 60)
    later(61)

    assert await store.hit("k", 1, 60) is None


async def test_failures_are_claimed_up_to_the_limit(throttle_store: Store) -> None:
    claims = await asyncio.gather(*(throttle_store.claim_failure("f", 3, 60) for _ in range(10)))

    assert [wait is None for _, wait in claims].count(True) == 3
    assert (await throttle_store.failure_state("f", 3, 60))[0] == 3


async def test_a_released_claim_is_free_again(throttle_store: Store) -> None:
    await throttle_store.claim_failure("f", 2, 60)
    stamp, _ = await throttle_store.claim_failure("f", 2, 60)

    await throttle_store.release_failure("f", stamp)

    assert await throttle_store.failure_state("f", 2, 60) == (1, None)


async def test_a_free_failure_is_no_lock_for_a_clock_behind(
    throttle_store: Store, later: Callable[[float], None]
) -> None:
    later(5)
    assert await throttle_store.claim_backoff("b") is None
    later(-1)

    assert await throttle_store.claim_backoff("b") is None


async def test_a_cooldown_of_zero_never_runs(throttle_store: Store) -> None:
    assert await throttle_store.claim_cooldown("c", 0) is None
    assert await throttle_store.claim_cooldown("c", 0) is None


async def test_a_busy_event_loop_is_not_an_outage() -> None:
    server = TcpFakeServer(("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = ratelimit_store._create_client(f"redis://127.0.0.1:{server.server_address[1]}/0")
    store = FallbackStore(RedisStore(client), MemoryStore())
    try:
        await store.hit("k", 5, 60)  # connect first
        pending = asyncio.create_task(store.hit("k", 5, 60))
        await asyncio.sleep(0)
        assert not pending.done()

        time.sleep(0.6)  # the loop is blocked while the reply is due
        await pending

        assert len(store.memory) == 0
        assert await client.get("rl:k") == "2"
    finally:
        await client.aclose()
        server.shutdown()
        server.server_close()


async def test_backoff_follows_the_python_schedule(
    throttle_store: Store, later: Callable[[float], None]
) -> None:
    # Far enough to reach the cap.
    for failures in range(1, FREE + 16):
        assert await throttle_store.claim_backoff("b") is None
        expected = lock_seconds(failures)
        if expected:
            wait = await throttle_store.claim_backoff("b")
            assert wait is not None and expected - 1 <= wait <= expected
            later(expected)
    assert expected == settings.login_backoff_max_seconds


async def test_a_cooldown_is_claimed_once(throttle_store: Store) -> None:
    assert await throttle_store.claim_cooldown("c", 30) is None

    wait = await throttle_store.claim_cooldown("c", 30)

    assert wait is not None and 29 <= wait <= 30


async def test_clear_says_whether_there_was_anything(throttle_store: Store) -> None:
    await throttle_store.claim_cooldown("c", 30)

    assert await throttle_store.clear("c") is True
    assert await throttle_store.clear("c") is False
    assert await throttle_store.claim_cooldown("c", 30) is None


async def test_every_redis_key_expires() -> None:
    store = fake_redis_store()
    await store.hit("hit", 5, 600)
    await store.claim_failure("fail", 5, 300)
    await store.claim_backoff("login")
    await store.claim_cooldown("cooldown", 30)

    ttls = {key: await store.client.ttl(key) for key in await store.client.keys("*")}

    assert set(ttls) == {"rl:hit", "rl:fail", "rl:login", "rl:cooldown"}
    assert 595 <= ttls["rl:hit"] <= 600
    assert 295 <= ttls["rl:fail"] <= 300
    decay = settings.login_backoff_decay_seconds
    assert decay - 5 <= ttls["rl:login"] <= decay
    assert 25 <= ttls["rl:cooldown"] <= 30


async def test_two_clients_on_one_redis_share_a_budget() -> None:
    server = FakeServer()
    first, second = fake_redis_store(server), fake_redis_store(server)

    await first.hit("k", 2, 60)
    await second.hit("k", 2, 60)
    assert await first.hit("k", 2, 60) is not None

    await first.claim_failure("f", 2, 60)
    await second.claim_failure("f", 2, 60)
    assert (await first.failure_state("f", 2, 60))[1] is not None

    for _ in range(FREE + 1):
        assert await first.claim_backoff("b") is None
    assert await second.claim_backoff("b") is not None

    assert await first.claim_cooldown("c", 30) is None
    assert await second.claim_cooldown("c", 30) is not None


async def test_a_burst_gets_no_more_claims_than_a_queue(throttle_store: Store) -> None:
    results = await asyncio.gather(*(throttle_store.claim_backoff("b") for _ in range(FREE + 10)))

    assert results.count(None) == FREE + 1


async def test_an_outage_is_counted_in_memory_and_redis_is_used_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(ratelimit_store, "_SKIP_AFTER_FAILURE_SECONDS", 0.0)
    server = FakeServer()
    primary = fake_redis_store(server)
    store = FallbackStore(primary, MemoryStore())
    await store.hit("k", 2, 60)

    server.connected = False
    with caplog.at_level(logging.INFO, logger="app.ratelimit_store"):
        # The limit still applies, counted afresh.
        assert await store.hit("k", 2, 60) is None
        assert await store.hit("k", 2, 60) is None
        assert await store.hit("k", 2, 60) is not None
        server.connected = True
        assert await store.hit("k", 2, 60) is None
        assert await store.hit("k", 2, 60) is not None

    assert [record.levelname for record in caplog.records] == ["WARNING", "INFO"]
    assert await primary.client.get("rl:k") == "3"


async def test_redis_is_left_alone_right_after_a_failure() -> None:
    server = FakeServer()
    primary = fake_redis_store(server)
    store = FallbackStore(primary, MemoryStore())
    server.connected = False
    await store.hit("k", 5, 60)
    server.connected = True

    await store.hit("k", 5, 60)

    assert await primary.client.get("rl:k") is None


async def test_only_one_request_probes_a_redis_that_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary = fake_redis_store()
    probes = 0
    answer = asyncio.Event()

    async def unanswered(key: str, limit: int, window: int) -> int | None:
        nonlocal probes
        probes += 1
        if probes > 1:
            await answer.wait()
        raise TimeoutError

    monkeypatch.setattr(primary, "hit", unanswered)
    monkeypatch.setattr(ratelimit_store, "_SKIP_AFTER_FAILURE_SECONDS", 0.05)
    store = FallbackStore(primary, MemoryStore())
    await store.hit("k", 5, 60)
    await asyncio.sleep(0.06)

    probe = asyncio.create_task(store.hit("k", 5, 60))
    await asyncio.sleep(0)
    # Answered from memory while the probe is still waiting.
    async with asyncio.timeout(1):
        await store.hit("k", 5, 60)

    answer.set()
    await probe
    assert probes == 2


async def test_clear_reaches_both_sides() -> None:
    server = FakeServer()
    primary = fake_redis_store(server)
    store = FallbackStore(primary, MemoryStore())
    server.connected = False
    await store.claim_cooldown("c", 30)
    server.connected = True

    assert await store.clear("c") is True
    assert await store.memory.clear("c") is False


async def test_memory_is_swept_and_capped(
    monkeypatch: pytest.MonkeyPatch, later: Callable[[float], None]
) -> None:
    monkeypatch.setattr(ratelimit_store, "_MAX_TRACKED_KEYS", 3)
    store = MemoryStore()
    await store.claim_backoff("login")
    await store.claim_failure("failures", 5, 300)
    await store.claim_cooldown("expired", 1)
    for n in range(5):
        await store.hit(f"ip:{n}", 5, 120)

    later(ratelimit_store._SWEEP_INTERVAL_SECONDS)
    await store.hit("trigger", 5, 600)
    await store.hit("trigger", 5, 600)
    later(ratelimit_store._SWEEP_INTERVAL_SECONDS - 1)
    store._last_sweep = 0.0
    await store.claim_cooldown("other", 1)

    # Expired keys are gone and, over the cap, those closest to expiring too.
    assert set(store._entries) == {"login", "trigger", "failures", "other"}


async def test_without_a_url_the_app_counts_in_memory(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings, "environment", Environment.production)

    async with shared_store():
        assert isinstance(get_store(), MemoryStore)

    assert "REDIS_URL is unset" in caplog.text


@pytest.mark.parametrize("url", ["redis://127.0.0.1:1/0", "not-a-url"])
async def test_startup_never_fails_because_of_redis(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "redis_url", url)
    before = get_store()

    async with shared_store():
        assert await get_store().hit("k", 1, 60) is None
        assert await get_store().hit("k", 1, 60) is not None

    assert get_store() is before


async def test_the_app_shares_redis_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "redis_url", "redis://redis.invalid:6379/0")

    async with shared_store():
        store = get_store()
        assert isinstance(store, FallbackStore)
        assert isinstance(store.primary, RedisStore)
        # A full pool has to make a request wait, not fail it (see _create_client).
        assert isinstance(store.primary.client.connection_pool, BlockingConnectionPool)
