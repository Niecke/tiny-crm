"""The limits on business-card scanning a superuser sets (#630)."""

from httpx2 import AsyncClient

from app.config import settings
from tests.conftest import Account

URL = "/admin/card-limits"
LIMITS = {"scans_per_window": 5, "imports_per_window": 6, "max_waiting_scans": 7}


async def test_the_defaults_apply_until_saved_and_the_last_save_wins(
    client: AsyncClient, root: Account
) -> None:
    window = {"window_seconds": settings.rate_limit_window_seconds}
    read = await client.get(URL, headers=root.headers)
    assert read.status_code == 200, read.text
    assert read.json() == {
        "scans_per_window": 30,
        "imports_per_window": 30,
        "max_waiting_scans": 20,
        **window,
    }

    for limits in (LIMITS, {**LIMITS, "max_waiting_scans": 8}):
        saved = await client.put(URL, json=limits, headers=root.headers)
        assert saved.status_code == 200, saved.text
        assert saved.json() == {**limits, **window}
        assert (await client.get(URL, headers=root.headers)).json() == {**limits, **window}


async def test_only_a_superuser_reads_and_saves(
    client: AsyncClient, alice: Account, root: Account
) -> None:
    assert (await client.get(URL)).status_code == 401
    assert (await client.get(URL, headers=alice.headers)).status_code == 403
    assert (await client.put(URL, json=LIMITS, headers=alice.headers)).status_code == 403
    assert (await client.get(URL, headers=root.headers)).json()["scans_per_window"] == 30


async def test_values_out_of_range_are_refused(client: AsyncClient, root: Account) -> None:
    for wrong in (
        {"scans_per_window": 0},
        {"scans_per_window": 1001},
        {"imports_per_window": 0},
        {"imports_per_window": 1001},
        {"max_waiting_scans": 0},
        {"max_waiting_scans": 101},
    ):
        response = await client.put(URL, json={**LIMITS, **wrong}, headers=root.headers)
        assert response.status_code == 422, wrong
