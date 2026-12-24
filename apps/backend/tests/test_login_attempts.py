import pytest
from fastapi.testclient import TestClient

from app.api.routes import auth
from app.main import app
from app.services import auth_service, login_attempts


@pytest.fixture
def isolated_limiter(monkeypatch):
    monkeypatch.setattr(auth, "login_attempts", login_attempts.LoginAttempts())


@pytest.mark.usefixtures("isolated_limiter")
def test_should_return_429_when_attempts_exceed_the_email_and_peer_limit(client, monkeypatch):
    now = 100.0
    monkeypatch.setattr(login_attempts, "monotonic", lambda: now)
    payload = {"email": "owner@example.com", "password": "wrong-password"}

    for _ in range(login_attempts.EMAIL_ATTEMPTS_PER_PEER):
        assert client.post("/api/v1/auth/login", json=payload).status_code == 401

    response = client.post(
        "/api/v1/auth/login",
        json={**payload, "email": "OWNER@example.com"},
        headers={"X-Forwarded-For": "192.0.2.10"},
    )
    assert response.status_code == 429
    assert response.headers["retry-after"] == str(login_attempts.WINDOW_SECONDS)

    other_peer = TestClient(app, client=("other-peer", 50000))
    assert other_peer.post("/api/v1/auth/login", json=payload).status_code == 401
    now += login_attempts.WINDOW_SECONDS
    assert client.post("/api/v1/auth/login", json=payload).status_code == 401


@pytest.mark.usefixtures("isolated_limiter")
def test_should_limit_a_peer_when_the_email_changes_between_attempts(client, monkeypatch):
    monkeypatch.setattr(login_attempts, "ATTEMPTS_PER_PEER", 2)
    for index in range(3):
        response = client.post(
            "/api/v1/auth/login",
            json={"email": f"owner{index}@example.com", "password": "wrong-password"},
        )
        assert response.status_code == (401 if index < 2 else 429)


@pytest.mark.usefixtures("isolated_limiter")
def test_should_verify_a_dummy_hash_when_the_email_is_unknown(client, monkeypatch):
    checked = []
    verify_password = auth_service.verify_password

    def track_verify(password, digest):
        checked.append(digest)
        return verify_password(password, digest)

    monkeypatch.setattr(auth_service, "verify_password", track_verify)
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "missing@example.com", "password": "wrong-password"},
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid email or password"
    assert checked == [auth_service.DUMMY_PASSWORD_HASH]
