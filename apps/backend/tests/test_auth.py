import pytest

from app.core.config import Settings, settings


@pytest.mark.parametrize("provider", ["google", "entra"])
@pytest.mark.parametrize("step", ["start", "callback"])
def test_should_return_404_when_a_removed_login_route_is_requested(client, provider, step) -> None:
    assert client.get(f"/api/v1/auth/{provider}/{step}").status_code == 404


@pytest.mark.usefixtures("enable_registration")
def test_should_create_a_session_when_registration_succeeds(client) -> None:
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
def test_should_allow_a_new_login_when_the_user_has_logged_out(client) -> None:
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
def test_should_reject_login_when_the_password_does_not_match(client) -> None:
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
def test_should_remove_the_session_and_user_when_the_account_is_deleted(client) -> None:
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


def test_should_reject_register_when_registration_is_disabled_by_default(
    client, monkeypatch, tmp_path
):
    monkeypatch.delenv("ALLOW_REGISTRATION", raising=False)
    with monkeypatch.context() as local_settings:
        local_settings.chdir(tmp_path)
        default = Settings().allow_registration
    monkeypatch.setattr(settings, "allow_registration", default)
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


def test_should_reject_old_cookies_when_the_user_logs_out(client, enable_registration):
    register = client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "name": "Owner", "password": "private-password"},
    )
    old_cookie = f"{settings.session_cookie_name}={register.cookies[settings.session_cookie_name]}"
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/auth/me", headers={"Cookie": old_cookie}).status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.com", "password": "private-password"},
    )
    assert login.status_code == 200
    assert client.post("/api/v1/auth/logout", headers={"Cookie": old_cookie}).status_code == 204
    fresh_cookie = f"{settings.session_cookie_name}={login.cookies[settings.session_cookie_name]}"
    assert client.get("/api/v1/auth/me", headers={"Cookie": fresh_cookie}).status_code == 200


def test_should_reject_the_cookie_when_the_server_side_max_age_has_elapsed(
    client, enable_registration, monkeypatch
):
    from itsdangerous import TimestampSigner

    timestamp = 1_800_000_000
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: timestamp)
    register = client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "name": "Owner", "password": "private-password"},
    )
    assert register.status_code == 201
    assert client.get("/api/v1/auth/me").status_code == 200

    timestamp += settings.session_cookie_max_age + 1
    assert client.get("/api/v1/auth/me").status_code == 401


def test_should_return_401_when_the_session_user_no_longer_exists(client, enable_registration):
    register = client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "name": "Owner", "password": "private-password"},
    )
    old_cookie = f"{settings.session_cookie_name}={register.cookies[settings.session_cookie_name]}"
    assert client.delete("/api/v1/auth/me").status_code == 204
    assert client.get("/api/v1/accounts", headers={"Cookie": old_cookie}).status_code == 401
