"""The account endpoints: profile and the custom password change."""

from httpx2 import AsyncClient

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
