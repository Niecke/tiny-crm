"""Where the rate-limit counters live: Redis, or this process's memory (#245).

The backend's pods share one ephemeral Redis, so a limit holds across replicas
and survives a redeploy. Without REDIS_URL, and while Redis is unreachable,
each process counts in its own memory instead: limits still apply, per process
and starting at zero, and the CRM keeps working.

Every operation is atomic — a Lua script in Redis, a function without `await` in
memory — so of any number of requests arriving together, only as many get
through as arriving one after another would.

Keys never hold an email address; app/auth/throttle.py passes an HMAC of it.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Protocol

from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from app.config import Environment, settings

logger = logging.getLogger(__name__)

# A Redis that does not answer must not hold requests up. The read timeout is the
# generous one: it also runs while something else keeps the event loop busy, and
# one stalled read must not pass for an outage, which would forget every count.
_CONNECT_TIMEOUT_SECONDS = 1.0
_TIMEOUT_SECONDS = 2.0
# After a failed call Redis is left alone this long, so an outage does not add a
# timeout to every request.
_SKIP_AFTER_FAILURE_SECONDS = 5.0
# Connections per process, and how long a request waits for a free one.
_MAX_CONNECTIONS = 50
_POOL_WAIT_SECONDS = 2.0

_PREFIX = "rl:"

# Without Redis, an attacker rotating source addresses would grow the dict
# without bound, so it is swept periodically and hard-capped.
_MAX_TRACKED_KEYS = 10_000
_SWEEP_INTERVAL_SECONDS = 60.0


def _now() -> float:
    """The one clock: pods compare the same time, and tests can move it."""
    return time.time()


def lock_seconds(failures: int) -> int:
    """How long `failures` consecutive failed logins lock the account."""
    over = failures - settings.login_backoff_free_failures
    if over <= 0:
        return 0
    # Capped before exponentiating, so a huge count cannot build a huge int.
    cap = settings.login_backoff_max_seconds
    return min(1 << min(over, cap.bit_length()), cap)


class Store(Protocol):
    async def hit(self, key: str, limit: int, window: int) -> int | None:
        """Count one request in a fixed window of `window` seconds.

        None while within `limit`, otherwise the seconds until the window ends.
        """
        ...

    async def claim_failure(self, key: str, limit: int, window: int) -> tuple[float, int | None]:
        """Take one of the `limit` places in a sliding window of failures.

        The wait is None if there was one: it stays taken unless the returned
        stamp is given back to `release_failure`. Otherwise nothing was added.
        """
        ...

    async def release_failure(self, key: str, stamp: float) -> None:
        """Give a claimed place back: the attempt was no failure."""
        ...

    async def failure_state(self, key: str, limit: int, window: int) -> tuple[int, int | None]:
        """The failures of the last `window` seconds (counted up to `limit`),
        and the seconds to wait if that many spend the budget."""
        ...

    async def claim_backoff(self, key: str) -> int | None:
        """Count a login attempt and set the lock it earns (`lock_seconds`).

        None: the attempt may go ahead. Otherwise the key is locked, nothing was
        counted, and the result is how many seconds remain.
        """
        ...

    async def claim_cooldown(self, key: str, seconds: int) -> int | None:
        """Start a cooldown; None when claimed, else the seconds still left."""
        ...

    async def clear(self, key: str) -> bool:
        """Forget `key`. True if there was anything."""
        ...


@dataclass
class _Entry:
    expires_at: float
    count: int = 0
    locked_until: float = 0.0
    last_event_at: float = 0.0
    failures: list[float] = field(default_factory=list)


class MemoryStore:
    """Counters of this process only. No method awaits anything, so each one is
    atomic on the event loop."""

    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        self._last_sweep = 0.0

    def __len__(self) -> int:
        return len(self._entries)

    def _sweep(self, now: float) -> None:
        if now - self._last_sweep < _SWEEP_INTERVAL_SECONDS:
            return
        self._last_sweep = now
        for key in [k for k, entry in self._entries.items() if entry.expires_at <= now]:
            del self._entries[key]
        # Still over the cap: an active flood. Evict what is closest to
        # expiring anyway, as Redis does with `volatile-ttl`.
        excess = len(self._entries) - _MAX_TRACKED_KEYS
        if excess > 0:
            by_expiry = sorted(self._entries, key=lambda k: self._entries[k].expires_at)
            for key in by_expiry[:excess]:
                del self._entries[key]

    def _get(self, key: str, now: float) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is not None and entry.expires_at <= now:
            del self._entries[key]
            return None
        return entry

    async def hit(self, key: str, limit: int, window: int) -> int | None:
        now = _now()
        self._sweep(now)
        entry = self._get(key, now)
        if entry is None:
            entry = self._entries[key] = _Entry(expires_at=now + window)
        entry.count += 1
        if entry.count <= limit:
            return None
        return max(1, math.ceil(entry.expires_at - now))

    async def claim_failure(self, key: str, limit: int, window: int) -> tuple[float, int | None]:
        _, wait = await self.failure_state(key, limit, window)
        now = _now()
        if wait is not None:
            return now, wait
        self._sweep(now)
        entry = self._get(key, now)
        if entry is None:
            entry = self._entries[key] = _Entry(expires_at=now + window)
        entry.failures.append(now)
        del entry.failures[:-limit]
        entry.expires_at = now + window
        return now, None

    async def release_failure(self, key: str, stamp: float) -> None:
        entry = self._entries.get(key)
        if entry is not None and stamp in entry.failures:
            entry.failures.remove(stamp)

    async def failure_state(self, key: str, limit: int, window: int) -> tuple[int, int | None]:
        now = _now()
        entry = self._get(key, now)
        if entry is None:
            return 0, None
        count = sum(1 for stamp in entry.failures if stamp > now - window)
        if count < limit or not count:
            return count, None
        # Allowed again once the `limit`-th newest failure leaves the window.
        return count, max(1, int(window - (now - entry.failures[-limit])) + 1)

    async def claim_backoff(self, key: str) -> int | None:
        now = _now()
        self._sweep(now)
        entry = self._get(key, now)
        if entry is not None and entry.locked_until > now:
            return math.ceil(entry.locked_until - now)
        decay = settings.login_backoff_decay_seconds
        if entry is None or entry.last_event_at <= now - decay:
            entry = self._entries[key] = _Entry(expires_at=now + decay)
        entry.count += 1
        entry.last_event_at = now
        seconds = lock_seconds(entry.count)
        # 0, not `now`: a request a moment behind would read `now` as a lock.
        entry.locked_until = now + seconds if seconds else 0.0
        entry.expires_at = now + max(decay, seconds)
        return None

    async def claim_cooldown(self, key: str, seconds: int) -> int | None:
        if seconds <= 0:
            return None
        now = _now()
        self._sweep(now)
        entry = self._get(key, now)
        if entry is not None:
            return max(1, math.ceil(entry.expires_at - now))
        self._entries[key] = _Entry(expires_at=now + seconds)
        return None

    async def clear(self, key: str) -> bool:
        found = self._get(key, _now()) is not None
        self._entries.pop(key, None)
        return found


# The scripts answer 0 for "go ahead"; a wait is always at least 1.

# ARGV: limit, window in ms
_HIT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('PEXPIRE', KEYS[1], ARGV[2]) end
if count <= tonumber(ARGV[1]) then return 0 end
return math.max(1, math.ceil(redis.call('PTTL', KEYS[1]) / 1000))
"""

# ARGV: now, window, limit, 1 to claim a place
_FAILURES = """
local now, window, limit = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local stamps = redis.call('LRANGE', KEYS[1], 0, -1)
local count = 0
for _, stamp in ipairs(stamps) do
  if tonumber(stamp) > now - window then count = count + 1 end
end
if count >= limit and count > 0 then
  local oldest = tonumber(stamps[#stamps - limit + 1])
  return {count, math.max(1, math.floor(window - (now - oldest)) + 1)}
end
if ARGV[4] == '1' then
  redis.call('RPUSH', KEYS[1], ARGV[1])
  redis.call('LTRIM', KEYS[1], -limit, -1)
  redis.call('PEXPIRE', KEYS[1], window * 1000)
end
return {count, 0}
"""

# ARGV: now, free failures, cap, decay. The schedule is lock_seconds().
_BACKOFF = """
local now, free = tonumber(ARGV[1]), tonumber(ARGV[2])
local cap, decay = tonumber(ARGV[3]), tonumber(ARGV[4])
local stored = redis.call('HMGET', KEYS[1], 'count', 'locked_until', 'last_event_at')
local count = tonumber(stored[1]) or 0
local locked_until = tonumber(stored[2]) or 0
if locked_until > now then return math.ceil(locked_until - now) end
if (tonumber(stored[3]) or 0) <= now - decay then count = 0 end
count = count + 1
local seconds = 0
if count > free then seconds = math.min(2 ^ (count - free), cap) end
local until_ = 0
if seconds > 0 then until_ = string.format('%.6f', now + seconds) end
redis.call('HSET', KEYS[1], 'count', count, 'locked_until', until_, 'last_event_at', ARGV[1])
redis.call('EXPIRE', KEYS[1], math.max(decay, seconds))
return 0
"""

# ARGV: seconds
_COOLDOWN = """
if redis.call('SET', KEYS[1], '1', 'NX', 'EX', ARGV[1]) then return 0 end
return math.max(1, math.ceil(redis.call('PTTL', KEYS[1]) / 1000))
"""


class RedisStore:
    """Counters shared by everything that uses the same Redis."""

    def __init__(self, client: Redis) -> None:
        self.client = client
        self._hit = client.register_script(_HIT)
        self._failures = client.register_script(_FAILURES)
        self._backoff = client.register_script(_BACKOFF)
        self._cooldown = client.register_script(_COOLDOWN)

    async def hit(self, key: str, limit: int, window: int) -> int | None:
        wait = await self._hit(keys=[_PREFIX + key], args=[limit, window * 1000])
        return int(wait) or None

    async def _failure_window(
        self, key: str, limit: int, window: int, now: float, *, claim: bool
    ) -> tuple[int, int | None]:
        count, wait = await self._failures(
            keys=[_PREFIX + key], args=[f"{now:.6f}", window, limit, int(claim)]
        )
        return int(count), int(wait) or None

    async def claim_failure(self, key: str, limit: int, window: int) -> tuple[float, int | None]:
        # Rounded as it is stored, so release_failure finds it again.
        now = round(_now(), 6)
        _, wait = await self._failure_window(key, limit, window, now, claim=True)
        return now, wait

    async def release_failure(self, key: str, stamp: float) -> None:
        await self.client.lrem(_PREFIX + key, -1, f"{stamp:.6f}")

    async def failure_state(self, key: str, limit: int, window: int) -> tuple[int, int | None]:
        return await self._failure_window(key, limit, window, _now(), claim=False)

    async def claim_backoff(self, key: str) -> int | None:
        wait = await self._backoff(
            keys=[_PREFIX + key],
            args=[
                f"{_now():.6f}",
                settings.login_backoff_free_failures,
                settings.login_backoff_max_seconds,
                settings.login_backoff_decay_seconds,
            ],
        )
        return int(wait) or None

    async def claim_cooldown(self, key: str, seconds: int) -> int | None:
        if seconds <= 0:
            return None
        wait = await self._cooldown(keys=[_PREFIX + key], args=[seconds])
        return int(wait) or None

    async def clear(self, key: str) -> bool:
        return bool(await self.client.delete(_PREFIX + key))


class FallbackStore:
    """Redis while it answers, this process's memory while it does not."""

    def __init__(self, primary: RedisStore, memory: MemoryStore) -> None:
        self.primary = primary
        self.memory = memory
        self._down = False
        self._retry_at = 0.0

    async def _run[T](self, operation: Callable[[Store], Awaitable[T]]) -> T:
        now = time.monotonic()
        if now >= self._retry_at:
            if self._down:
                # One request probes; the others do not wait for its timeout too.
                self._retry_at = now + _SKIP_AFTER_FAILURE_SECONDS
            try:
                result = await operation(self.primary)
            except (RedisError, OSError) as exc:
                self._retry_at = time.monotonic() + _SKIP_AFTER_FAILURE_SECONDS
                if not self._down:
                    self._down = True
                    logger.warning(
                        "Redis unavailable (%s): rate limits are counted in memory, per process",
                        type(exc).__name__,
                    )
            else:
                if self._down:
                    self._down = False
                    self._retry_at = 0.0
                    logger.info("Redis is back: rate limits are shared again")
                return result
        return await operation(self.memory)

    async def hit(self, key: str, limit: int, window: int) -> int | None:
        return await self._run(lambda store: store.hit(key, limit, window))

    async def claim_failure(self, key: str, limit: int, window: int) -> tuple[float, int | None]:
        return await self._run(lambda store: store.claim_failure(key, limit, window))

    async def release_failure(self, key: str, stamp: float) -> None:
        await self._run(lambda store: store.release_failure(key, stamp))

    async def failure_state(self, key: str, limit: int, window: int) -> tuple[int, int | None]:
        return await self._run(lambda store: store.failure_state(key, limit, window))

    async def claim_backoff(self, key: str) -> int | None:
        return await self._run(lambda store: store.claim_backoff(key))

    async def claim_cooldown(self, key: str, seconds: int) -> int | None:
        return await self._run(lambda store: store.claim_cooldown(key, seconds))

    async def clear(self, key: str) -> bool:
        # Memory too: an outage may have left something there.
        in_memory = await self.memory.clear(key)
        return await self._run(lambda store: store.clear(key)) or in_memory


_store: Store = MemoryStore()


def get_store() -> Store:
    """The store in use. Read per call: the lifespan swaps it."""
    return _store


def _create_client(url: str) -> Redis:
    # A blocking pool: redis-py's default one raises once all connections are
    # in use, so a burst would look like an outage and be counted afresh in
    # memory. No retries: the asyncio client retries with backoff by default,
    # which would stall requests during an outage.
    pool = BlockingConnectionPool.from_url(
        url,
        max_connections=_MAX_CONNECTIONS,
        timeout=_POOL_WAIT_SECONDS,
        socket_connect_timeout=_CONNECT_TIMEOUT_SECONDS,
        socket_timeout=_TIMEOUT_SECONDS,
        retry=Retry(NoBackoff(), 0),
        decode_responses=True,
    )
    # from_pool: closing the client closes the pool too.
    return Redis.from_pool(pool)


@asynccontextmanager
async def _using(store: Store) -> AsyncIterator[None]:
    global _store
    previous, _store = _store, store
    try:
        yield
    finally:
        _store = previous


@asynccontextmanager
async def shared_store() -> AsyncIterator[None]:
    """For the API's lifetime: Redis with the in-memory fallback, if configured.

    Never fails because of Redis. The connection is made on first use.
    """
    client: Redis | None = None
    if settings.redis_url:
        try:
            client = _create_client(settings.redis_url)
        except ValueError as exc:
            logger.error("REDIS_URL is not usable, rate limits are counted in memory: %s", exc)
    elif settings.environment is Environment.production:
        logger.warning(
            "REDIS_URL is unset: rate limits are counted in memory, per process, "
            "and reset on every restart"
        )
    if client is None:
        yield
        return
    try:
        async with _using(FallbackStore(RedisStore(client), MemoryStore())):
            yield
    finally:
        await client.aclose()


@asynccontextmanager
async def redis_only_store(url: str) -> AsyncIterator[None]:
    """For the operator CLI: Redis without the fallback, so that a change that
    did not reach it raises (RedisError, OSError) instead of seeming to work."""
    client = _create_client(url)
    try:
        async with _using(RedisStore(client)):
            yield
    finally:
        await client.aclose()
