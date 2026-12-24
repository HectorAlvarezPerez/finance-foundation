import os
import secrets
import subprocess
import sys

import pytest


@pytest.fixture
def production_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SESSION_SECRET_KEY", secrets.token_hex(32))
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")
    monkeypatch.setenv("ALLOW_DEV_USER_HEADER", "false")
    monkeypatch.setenv("ALLOW_REGISTRATION", "false")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'production.db'}")


@pytest.mark.usefixtures("production_environment")
@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("SESSION_SECRET_KEY", None),
        ("SESSION_SECRET_KEY", "short-secret"),
        ("SESSION_SECRET_KEY", "replace-with-a-long-random-secret"),
        ("ALLOW_DEV_USER_HEADER", "true"),
        ("SESSION_COOKIE_SECURE", "false"),
    ],
    ids=["default-secret", "short-secret", "known-secret", "dev-header", "insecure-cookie"],
)
def test_should_refuse_to_start_when_production_auth_settings_are_unsafe(
    variable, value, tmp_path
):
    environment = os.environ.copy()
    if value is None:
        environment.pop(variable)
    else:
        environment[variable] = value

    result = subprocess.run(
        [sys.executable, "-c", "from app.main import app"],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode != 0
    assert variable in result.stderr


@pytest.mark.usefixtures("production_environment")
def test_should_hide_docs_and_set_secure_cookie_when_running_in_production(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
from fastapi.testclient import TestClient
from app.db.base import Base
from app.db.session import engine
from app.main import app
from app.set_owner_password import main
from unittest.mock import patch

Base.metadata.create_all(engine)
with patch("sys.argv", ["set_owner_password", "owner@example.com"]), patch(
    "app.set_owner_password.getpass.getpass", return_value="some-private-password"
):
    main()

client = TestClient(app, base_url="https://testserver")
assert all(client.get(path).status_code == 404 for path in ("/docs", "/redoc", "/openapi.json"))
response = client.post(
    "/api/v1/auth/login",
    json={"email": "owner@example.com", "password": "some-private-password"},
)
assert response.status_code == 200 and "; Secure" in response.headers["set-cookie"]
""".strip(),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
