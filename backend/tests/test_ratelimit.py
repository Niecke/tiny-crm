"""Unit tests for the login throttle's sliding window, on both stores."""

from collections.abc import Callable

import pytest

from app import ratelimit
from app.config import settings

pytestmark = pytest.mark.usefixtures("throttle_store")


async def _fail(ip: str, times: int) -> None:
    for _ in range(times):
        await ratelimit.record_failed_login(ip)


async def test_an_address_is_allowed_until_its_budget_is_spent() -> None:
    await _fail("10.0.0.1", settings.login_max_failures - 1)
    assert await ratelimit.retry_after_seconds("10.0.0.1") is None

    await _fail("10.0.0.1", 1)

    retry_after = await ratelimit.retry_after_seconds("10.0.0.1")
    assert retry_after is not None
    assert 0 < retry_after <= settings.login_failure_window_seconds + 1


async def test_budgets_do_not_leak_between_addresses() -> None:
    await _fail("10.0.0.1", settings.login_max_failures)

    assert await ratelimit.retry_after_seconds("10.0.0.2") is None


async def test_an_untracked_address_is_allowed() -> None:
    assert await ratelimit.retry_after_seconds("10.0.0.9") is None


async def test_failures_age_out_of_the_window(later: Callable[[float], None]) -> None:
    await _fail("10.0.0.3", settings.login_max_failures)
    later(settings.login_failure_window_seconds + 1)

    assert await ratelimit.retry_after_seconds("10.0.0.3") is None


async def test_the_window_slides(later: Callable[[float], None]) -> None:
    """One old failure ageing out frees one attempt, not the whole budget."""
    await _fail("10.0.0.4", 1)
    later(settings.login_failure_window_seconds - 10)
    await _fail("10.0.0.4", settings.login_max_failures - 1)
    wait = await ratelimit.retry_after_seconds("10.0.0.4")
    assert wait is not None and wait <= 11

    later(11)
    assert await ratelimit.retry_after_seconds("10.0.0.4") is None
    await _fail("10.0.0.4", 1)
    assert await ratelimit.retry_after_seconds("10.0.0.4") is not None
