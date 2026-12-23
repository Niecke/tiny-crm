"""The keep flag (#596) on organizations and contacts."""

from datetime import date

import pytest
from httpx2 import AsyncClient

from tests.conftest import Account, create_resource


@pytest.mark.parametrize("path", ["/organizations/", "/contacts/"])
async def test_the_keep_flag_is_set_cleared_and_recorded(
    client: AsyncClient, alice: Account, path: str
) -> None:
    created = await create_resource(client, alice, path, {"name": "Acme"})
    url = f"{path}{created['id']}"
    assert created["retention_keep"] is False

    kept = await client.patch(url, json={"retention_keep": True}, headers=alice.headers)
    assert kept.json()["retention_keep"] is True
    blank = await client.patch(url, json={"retention_keep": None}, headers=alice.headers)
    assert blank.status_code == 422
    cleared = await client.patch(url, json={"retention_keep": False}, headers=alice.headers)
    assert cleared.json()["retention_keep"] is False

    history = await client.get(
        f"/history/{path.strip('/')[:-1]}/{created['id']}", headers=alice.headers
    )
    assert history.status_code == 200, history.text
    assert "retention_keep" in history.text


@pytest.mark.parametrize("path", ["/organizations/", "/contacts/"])
async def test_the_retention_state_of_a_new_record(
    client: AsyncClient, alice: Account, bob: Account, path: str
) -> None:
    created = await create_resource(client, alice, path, {"name": "Acme"})
    url = f"{path}{created['id']}/retention"

    response = await client.get(url, headers=alice.headers)

    body = response.json()
    assert (body["status"], body["reasons"]) == ("not_outreach", [])
    last = date.fromisoformat(body["last_contact_on"])
    assert date.fromisoformat(body["due_on"]).year == last.year + 2
    assert (await client.get(url, headers=bob.headers)).status_code == 404


@pytest.mark.parametrize("kept", ["survivor", "duplicate"])
async def test_the_keep_flag_survives_a_merge(
    client: AsyncClient, alice: Account, kept: str
) -> None:
    ids = {
        name: (
            await create_resource(
                client, alice, "/contacts/", {"name": name, "retention_keep": name == kept}
            )
        )["id"]
        for name in ("survivor", "duplicate")
    }

    merged = await client.post(
        f"/contacts/{ids['survivor']}/merge",
        json={"duplicate_id": ids["duplicate"]},
        headers=alice.headers,
    )

    assert merged.json()["retention_keep"] is True
