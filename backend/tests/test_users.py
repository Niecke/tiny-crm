"""The account endpoints: profile and the custom password change."""

import pytest
from httpx2 import AsyncClient, Response

from app.config import settings
from tests.conftest import Account


async def test_the_profile_reports_the_signed_in_account(
    client: AsyncClient, alice: Account
) -> None:
    response = await client.get("/users/me", headers=alice.headers)

    assert response.status_code == 200
    assert response.json()["email"] == alice.email
    assert response.json()["password_changed_at"] is None
    assert "hashed_password" not in response.json()


async def test_the_profile_cannot_be_patched(client: AsyncClient, alice: Account) -> None:
    """#150: fastapi-users' PATCH /users/me set a password without the old one
    and changed the address password-reset links go to."""
    response = await client.patch(
        "/users/me",
        json={"password": "attacker-chosen", "email": "evil@example.com"},
        headers=alice.headers,
    )
    assert response.status_code == 405

    stolen = await client.post(
        "/auth/jwt/login", data={"username": "evil@example.com", "password": "attacker-chosen"}
    )
    assert stolen.status_code == 400
    profile = await client.get("/users/me", headers=alice.headers)
    assert profile.json()["email"] == alice.email


async def test_other_accounts_are_not_reachable(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    """fastapi-users' router also served /users/{id} to superusers."""
    response = await client.get(f"/users/{bob.id}", headers=alice.headers)

    assert response.status_code == 404


async def test_changing_the_password_invalidates_the_old_one(
    client: AsyncClient, alice: Account
) -> None:
    response = await client.post(
        "/users/me/password",
        json={"old_password": alice.password, "new_password": "a-much-better-secret"},
        headers=alice.headers,
    )
    assert response.status_code == 204

    old = await client.post(
        "/auth/jwt/login", data={"username": alice.email, "password": alice.password}
    )
    assert old.status_code == 400

    new = await client.post(
        "/auth/jwt/login",
        data={"username": alice.email, "password": "a-much-better-secret"},
    )
    assert new.status_code == 200

    profile = await client.get("/users/me", headers=alice.headers)
    assert profile.json()["password_changed_at"] is not None


async def test_the_old_password_must_be_right(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/users/me/password",
        json={"old_password": "wrong", "new_password": "a-much-better-secret"},
        headers=alice.headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "INVALID_OLD_PASSWORD"


async def _change_password(client: AsyncClient, account: Account, old_password: str) -> Response:
    return await client.post(
        "/users/me/password",
        json={"old_password": old_password, "new_password": "a-much-better-secret"},
        headers=account.headers,
    )


async def test_old_password_guesses_run_into_the_account_backoff(
    client: AsyncClient, alice: Account
) -> None:
    statuses = [(await _change_password(client, alice, "wrong")).status_code for _ in range(5)]

    assert statuses == [400, 400, 400, 400, 429]
    # Locked means locked: the right password too, here and at sign-in.
    locked = await _change_password(client, alice, alice.password)
    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) >= 1
    login = await client.post(
        "/auth/jwt/login", data={"username": alice.email, "password": alice.password}
    )
    assert login.status_code == 429


async def test_a_right_old_password_clears_the_backoff(client: AsyncClient, alice: Account) -> None:
    for _ in range(2):
        await _change_password(client, alice, "wrong")
    assert (await _change_password(client, alice, alice.password)).status_code == 204

    for _ in range(3):
        assert (await _change_password(client, alice, "wrong")).status_code == 400


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/users/me/password", {"old_password": "wrong", "new_password": "a-much-better-secret"}),
        ("/users/me/mfa/confirm", {"password": "wrong", "code": "000000"}),
    ],
)
async def test_guesses_count_against_the_address(
    client: AsyncClient,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict[str, str],
) -> None:
    monkeypatch.setattr(settings, "login_max_failures", 2)
    # Confirm checks nothing without a pending setup.
    await client.post("/users/me/mfa/setup", headers=alice.headers)

    statuses = [
        (await client.post(path, json=body, headers=alice.headers)).status_code for _ in range(3)
    ]

    # The account backoff alone would still answer 400 to the third.
    assert statuses == [400, 400, 429]


async def test_a_too_short_password_is_rejected(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/users/me/password",
        json={"old_password": alice.password, "new_password": "short"},
        headers=alice.headers,
    )

    assert response.status_code == 422


async def test_changing_a_password_needs_a_token(client: AsyncClient) -> None:
    response = await client.post(
        "/users/me/password",
        json={"old_password": "whatever", "new_password": "a-much-better-secret"},
    )

    assert response.status_code == 401


async def test_the_profile_reports_the_classic_theme_by_default(
    client: AsyncClient, alice: Account
) -> None:
    response = await client.get("/users/me", headers=alice.headers)

    assert response.json()["ui_theme"] == "classic"


async def test_the_theme_can_be_changed_and_is_remembered(
    client: AsyncClient, alice: Account
) -> None:
    response = await client.put(
        "/users/me/preferences", json={"ui_theme": "new"}, headers=alice.headers
    )
    assert response.status_code == 200
    assert response.json()["ui_theme"] == "new"
    assert response.json()["email"] == alice.email

    profile = await client.get("/users/me", headers=alice.headers)
    assert profile.json()["ui_theme"] == "new"

    back = await client.put(
        "/users/me/preferences", json={"ui_theme": "classic"}, headers=alice.headers
    )
    assert back.status_code == 200
    profile = await client.get("/users/me", headers=alice.headers)
    assert profile.json()["ui_theme"] == "classic"


async def test_the_theme_is_per_account(client: AsyncClient, alice: Account, bob: Account) -> None:
    await client.put("/users/me/preferences", json={"ui_theme": "new"}, headers=alice.headers)

    profile = await client.get("/users/me", headers=bob.headers)
    assert profile.json()["ui_theme"] == "classic"


async def test_an_unknown_theme_is_rejected(client: AsyncClient, alice: Account) -> None:
    response = await client.put(
        "/users/me/preferences", json={"ui_theme": "neon"}, headers=alice.headers
    )
    assert response.status_code == 422

    profile = await client.get("/users/me", headers=alice.headers)
    assert profile.json()["ui_theme"] == "classic"


async def test_changing_the_theme_needs_a_token(client: AsyncClient) -> None:
    response = await client.put("/users/me/preferences", json={"ui_theme": "new"})

    assert response.status_code == 401


async def test_changing_the_theme_keeps_other_sessions(client: AsyncClient, alice: Account) -> None:
    """Not a credential change: another device stays signed in and sees the choice."""
    login = await client.post(
        "/auth/jwt/login", data={"username": alice.email, "password": alice.password}
    )
    other_device = {"Authorization": f"Bearer {login.json()['access_token']}"}

    await client.put("/users/me/preferences", json={"ui_theme": "new"}, headers=alice.headers)

    profile = await client.get("/users/me", headers=other_device)
    assert profile.status_code == 200
    assert profile.json()["ui_theme"] == "new"


# --- Notifications (#550) ----------------------------------------------------


async def test_the_profile_reports_the_mail_defaults(client: AsyncClient, alice: Account) -> None:
    body = (await client.get("/users/me", headers=alice.headers)).json()

    assert body["briefing_channel"] == "email"
    assert body["briefing_enabled"] is True
    assert body["weekly_digest_enabled"] is True


async def test_any_subset_of_the_preferences_can_be_changed(
    client: AsyncClient, alice: Account
) -> None:
    response = await client.put(
        "/users/me/preferences", json={"briefing_channel": "both"}, headers=alice.headers
    )
    assert response.status_code == 200
    assert response.json()["briefing_channel"] == "both"

    response = await client.put(
        "/users/me/preferences",
        json={"briefing_enabled": False, "weekly_digest_enabled": False},
        headers=alice.headers,
    )

    body = (await client.get("/users/me", headers=alice.headers)).json()
    assert response.status_code == 200
    # What was not sent stays as it was.
    assert (body["briefing_channel"], body["ui_theme"]) == ("both", "classic")
    assert (body["briefing_enabled"], body["weekly_digest_enabled"]) == (False, False)


async def test_the_theme_alone_still_works_and_touches_nothing_else(
    client: AsyncClient, alice: Account
) -> None:
    await client.put(
        "/users/me/preferences", json={"briefing_channel": "slack"}, headers=alice.headers
    )

    response = await client.put(
        "/users/me/preferences", json={"ui_theme": "new"}, headers=alice.headers
    )

    assert response.status_code == 200
    assert response.json()["ui_theme"] == "new"
    assert response.json()["briefing_channel"] == "slack"


async def test_an_empty_update_changes_nothing(client: AsyncClient, alice: Account) -> None:
    before = (await client.get("/users/me", headers=alice.headers)).json()

    response = await client.put("/users/me/preferences", json={}, headers=alice.headers)

    assert response.status_code == 200
    assert response.json() == before


@pytest.mark.parametrize(
    "body",
    [
        {"briefing_channel": "sms"},
        {"briefing_channel": None},
        {"briefing_enabled": None},
        {"weekly_digest_enabled": None},
        {"ui_theme": None},
        {"briefing_enabled": "maybe"},
    ],
)
async def test_an_unknown_value_or_an_explicit_null_is_a_422(
    client: AsyncClient, alice: Account, body: dict[str, object]
) -> None:
    response = await client.put("/users/me/preferences", json=body, headers=alice.headers)

    assert response.status_code == 422
    profile = (await client.get("/users/me", headers=alice.headers)).json()
    assert profile["briefing_channel"] == "email"
    assert profile["briefing_enabled"] is True


async def test_notification_preferences_are_per_account(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await client.put(
        "/users/me/preferences",
        json={"briefing_channel": "slack", "weekly_digest_enabled": False},
        headers=alice.headers,
    )

    profile = (await client.get("/users/me", headers=bob.headers)).json()
    assert profile["briefing_channel"] == "email"
    assert profile["weekly_digest_enabled"] is True
