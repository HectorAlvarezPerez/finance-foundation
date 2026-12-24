import sys

import pytest
from conftest import TestingSessionLocal

from app import set_owner_password
from app.models.account import Account
from app.models.enums import AccountType
from app.models.user import User
from app.repositories.user_credential_repository import UserCredentialRepository

EMAIL = "owner@example.com"
PASSWORD = "a-private-owner-password"


@pytest.fixture
def run_owner_command(monkeypatch):
    def run(email: str = EMAIL):
        monkeypatch.setattr(sys, "argv", ["set_owner_password", email])
        monkeypatch.setattr(set_owner_password, "SessionLocal", TestingSessionLocal)
        monkeypatch.setattr(set_owner_password.getpass, "getpass", lambda _prompt: PASSWORD)
        set_owner_password.main()

    return run


def test_should_create_the_owner_when_the_database_is_empty(client, run_owner_command):
    run_owner_command()
    response = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert response.status_code == 200
    assert response.json()["email"] == EMAIL


def test_should_preserve_data_when_a_google_only_owner_sets_a_password(client, run_owner_command):
    with TestingSessionLocal.begin() as db:
        owner = User(email=EMAIL, name="Existing Owner", auth_provider_user_id="google:old-subject")
        db.add(owner)
        db.flush()
        user_id = owner.id
        db.add(
            Account(
                user_id=user_id, name="Existing account", type=AccountType.CHECKING, currency="EUR"
            )
        )
        assert UserCredentialRepository(db).get_for_user(user_id=user_id) is None

    run_owner_command()
    login = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    assert login.json()["id"] == str(user_id)
    assert login.json()["name"] == "Existing Owner"
    response = client.get("/api/v1/accounts")
    assert response.status_code == 200
    assert response.json()["items"][0]["name"] == "Existing account"
    with TestingSessionLocal() as db:
        assert db.get_one(User, user_id).auth_provider_user_id == "google:old-subject"


def test_should_refuse_to_create_another_user_when_the_email_does_not_match(
    user_id, run_owner_command
):
    with pytest.raises(SystemExit, match="already has users"):
        run_owner_command()


def test_should_revoke_existing_sessions_when_the_owner_changes_the_password(
    client, monkeypatch, run_owner_command
):
    run_owner_command()
    login = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200

    new_password = "a-different-owner-password"
    monkeypatch.setattr(set_owner_password.getpass, "getpass", lambda _prompt: new_password)
    set_owner_password.main()
    assert client.get("/api/v1/auth/me").status_code == 401
    old_login = client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert old_login.status_code == 401
    assert client.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": new_password}
    ).status_code == 200
