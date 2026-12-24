import pytest

from app.core.config import Settings, settings


@pytest.mark.parametrize("provider", ["google", "entra"])
@pytest.mark.parametrize("step", ["start", "callback"])
def test_should_return_404_when_a_removed_login_route_is_requested(client, provider, step) -> None:
    assert client.get(f"/api/v1/auth/{provider}/{step}").status_code == 404


@pytest.mark.usefixtures("enable_registration")
def test_register_sets_session_and_returns_user(client) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "new-user@example.com",
            "name": "New User",
            "password": "supersecret123",
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["email"] == "new-user@example.com"
    assert payload["name"] == "New User"
    assert "finance_foundation_session" in response.headers.get("set-cookie", "")

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "new-user@example.com"


@pytest.mark.usefixtures("enable_registration")
def test_login_and_logout_flow(client) -> None:
    register = client.post(
        "/api/v1/auth/register",
        json={
            "email": "login-user@example.com",
            "name": "Login User",
            "password": "anothersecret123",
        },
    )
    assert register.status_code == 201

    logout = client.post("/api/v1/auth/logout")
    assert logout.status_code == 204

    unauthenticated = client.get("/api/v1/auth/me")
    assert unauthenticated.status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "login-user@example.com",
            "password": "anothersecret123",
        },
    )
    assert login.status_code == 200

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "login-user@example.com"


@pytest.mark.usefixtures("enable_registration")
def test_login_rejects_invalid_credentials(client) -> None:
    register = client.post(
        "/api/v1/auth/register",
        json={
            "email": "bad-login@example.com",
            "name": "Bad Login",
            "password": "yetanothersecret123",
        },
    )
    assert register.status_code == 201

    client.post("/api/v1/auth/logout")

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "bad-login@example.com",
            "password": "wrong-password",
        },
    )
    assert login.status_code == 401
    assert login.json()["detail"] == "Invalid email or password"


@pytest.mark.usefixtures("enable_registration")
def test_delete_current_account_removes_session_and_user(client) -> None:
    register = client.post(
        "/api/v1/auth/register",
        json={
            "email": "delete-me@example.com",
            "name": "Delete Me",
            "password": "permanentsecret123",
        },
    )
    assert register.status_code == 201

    delete_response = client.delete("/api/v1/auth/me")
    assert delete_response.status_code == 204

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={
            "email": "delete-me@example.com",
            "password": "permanentsecret123",
        },
    )
    assert login.status_code == 401


def test_should_reject_register_when_registration_is_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv("ALLOW_REGISTRATION", raising=False)
    monkeypatch.setattr(settings, "allow_registration", Settings(_env_file=None).allow_registration)
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "blocked@example.com",
            "name": "Blocked User",
            "password": "supersecret123",
        },
    )
    config = client.get("/api/v1/auth/config")

    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    assert config.json()["registration_enabled"] is False


@pytest.mark.usefixtures("enable_registration")
def test_should_allow_existing_user_to_login_when_registration_is_disabled(client) -> None:
    register = client.post(
        "/api/v1/auth/register",
        json={
            "email": "existing@example.com",
            "name": "Existing User",
            "password": "supersecret123",
        },
    )
    assert register.status_code == 201
    client.post("/api/v1/auth/logout")

    original = settings.allow_registration
    settings.allow_registration = False
    try:
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "existing@example.com", "password": "supersecret123"},
        )
    finally:
        settings.allow_registration = original

    assert login.status_code == 200
