import os
import re
import stat

import pytest
from conftest import TestingSessionLocal
from starlette.routing import Route

from app.agent_token import create_token
from app.core.agent_tokens import generate_agent_token, hash_agent_token
from app.core.config import settings
from app.core.security import create_session_token
from app.main import app
from app.models.agent import AgentToken

READ_PATHS = {
    "/api/v1/accounts",
    "/api/v1/accounts/{account_id}",
    "/api/v1/budgets",
    "/api/v1/budgets/{budget_id}",
    "/api/v1/budgets/spend",
    "/api/v1/categories",
    "/api/v1/categories/{category_id}",
    "/api/v1/categorization-rules",
    "/api/v1/insights/summary",
    "/api/v1/transactions",
    "/api/v1/transactions/{transaction_id}",
}
BATCH_PATHS = {
    ("POST", "/api/v1/agent-batches"),
    ("GET", "/api/v1/agent-batches/{batch_id}"),
    ("POST", "/api/v1/agent-batches/{batch_id}/undo"),
}


def test_should_reject_every_route_outside_the_allowlist_when_using_an_agent_token(
    client, user_id, agent_headers
):
    allowed = {("GET", path) for path in READ_PATHS} | BATCH_PATHS
    schema = app.openapi()
    operations = {
        (method.upper(), path) for path, methods in schema["paths"].items() for method in methods
    }
    bearer_operations = {
        (method, path)
        for method, path in operations
        if {"AgentBearer": []} in schema["paths"][path][method.lower()].get("security", [])
    }
    assert bearer_operations == operations & allowed
    public_routes = {
        (method, route.path)
        for route in app.routes
        if isinstance(route, Route) and route.include_in_schema is False
        for method in (route.methods or set())
    }
    excluded = (operations | public_routes) - allowed
    headers = agent_headers()
    session = f"{settings.session_cookie_name}={create_session_token(user_id, 0)}"
    for method, path in sorted(excluded):
        url = re.sub(r"\{[^}]+\}", str(user_id), path)
        for request_headers in (headers, {**headers, "Cookie": session}):
            response = client.request(method, url, headers=request_headers, follow_redirects=False)
            assert response.status_code == 401, (method, path, response.text)


@pytest.mark.parametrize("state", ["expired", "revoked", "malformed", "unknown", "missing-secret"])
def test_should_return_401_when_the_bearer_is_invalid_even_with_a_valid_session(
    client, user_id, agent_headers, state
):
    if state in {"expired", "revoked"}:
        authorization = agent_headers(state=state)["Authorization"]
    elif state == "unknown":
        authorization = f"Bearer {generate_agent_token()}"
    else:
        authorization = "Bearer malformed" if state == "malformed" else "Bearer"
    response = client.get(
        "/api/v1/accounts",
        headers={
            "Authorization": authorization,
            "Cookie": f"{settings.session_cookie_name}={create_session_token(user_id, 0)}",
        },
    )
    assert response.status_code == 401


def test_should_read_allowed_resources_when_using_a_read_token(client, agent_headers):
    headers = agent_headers(scope="read")
    for path in sorted(READ_PATHS):
        if "{" in path:
            continue
        params = {"year": 2026} if path.endswith(("/budgets", "/spend")) else {}
        response = client.get(path, headers=headers, params=params)
        assert response.status_code == 200, (path, response.text)
    with TestingSessionLocal() as db:
        assert db.query(AgentToken).one().last_used_at is not None


def test_should_store_only_the_hash_when_a_token_is_created(user_id, tmp_path, capsys):
    target = tmp_path / "agent-token"
    with TestingSessionLocal() as db:
        token_id = create_token(
            db, user_id=user_id, output=target, name="Test", scope="read", days=90
        )
        token = target.read_text().strip()
        record = db.get(AgentToken, token_id)
        assert record is not None
        assert record.token_hash == hash_agent_token(token)
        assert record.token_hash != token
        assert token.startswith("ffa_")
        assert stat.S_IMODE(os.stat(target).st_mode) == 0o600
        assert token not in capsys.readouterr().out
        with pytest.raises(FileExistsError):
            create_token(db, user_id=user_id, output=target, name="Test", scope="read", days=90)
        db.rollback()
        assert db.query(AgentToken).count() == 1
        assert target.read_text().strip() == token


def test_should_honor_session_revocation_when_a_browser_reads_an_agent_enabled_route(
    client, user_id, monkeypatch
):
    from app.models.user import User

    monkeypatch.setattr(settings, "allow_dev_user_header", False)
    cookie = {"Cookie": f"{settings.session_cookie_name}={create_session_token(user_id, 0)}"}
    assert client.get("/api/v1/accounts", headers=cookie).status_code == 200
    with TestingSessionLocal() as db:
        user = db.get(User, user_id)
        assert user is not None
        user.session_version += 1
        db.commit()
    assert client.get("/api/v1/accounts", headers=cookie).status_code == 401
