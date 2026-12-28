import uuid

import pytest
from conftest import TestingSessionLocal
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from app.core.config import settings
from app.main import app
from app.models.account import Account
from app.models.budget import Budget
from app.models.category import Category
from app.models.enums import CategoryType
from app.models.settings import Settings
from app.models.transaction import Transaction
from app.models.user import User
from app.models.user_credential import UserCredential


@pytest.mark.usefixtures("enable_registration")
def test_should_delete_all_owner_data_when_the_account_is_deleted_in_sqlite(client, user_id):
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "owner@example.com", "name": "Owner", "password": "private-password"},
    )
    assert response.status_code == 201
    owner_id = uuid.UUID(response.json()["id"])
    cookie = f"{settings.session_cookie_name}={response.cookies[settings.session_cookie_name]}"

    response = client.post(
        "/api/v1/accounts",
        json={
            "name": "Checking",
            "type": "checking",
            "currency": "EUR",
            "initial_balance": "125.00",
        },
    )
    assert response.status_code == 201

    with TestingSessionLocal.begin() as db:
        assert db.connection().exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        category = Category(user_id=owner_id, name="Food", type=CategoryType.EXPENSE)
        db.add(category)
        db.flush()
        db.add(
            Budget(year=2026, user_id=owner_id, category_id=category.id, currency="EUR", amount=10)
        )
        db.add(Settings(user_id=owner_id, default_currency="EUR", locale="es-ES", theme="system"))
        assert db.scalar(select(func.count()).select_from(Transaction)) == 1

    assert client.delete("/api/v1/auth/me").status_code == 204
    assert client.get("/api/v1/accounts", headers={"Cookie": cookie}).status_code == 401
    with TestingSessionLocal() as db:
        assert db.get(User, owner_id) is None
        assert db.get(User, user_id) is not None
        for model in (Account, Budget, Category, Settings, Transaction, UserCredential):
            assert db.scalar(select(model).where(model.user_id == owner_id)) is None
        assert db.connection().exec_driver_sql("PRAGMA foreign_key_check").first() is None


def test_should_report_orphans_when_starting_with_a_legacy_sqlite_database(tmp_path, monkeypatch):
    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    try:
        with legacy_engine.begin() as db:
            db.exec_driver_sql("CREATE TABLE parents (id INTEGER PRIMARY KEY)")
            db.exec_driver_sql("CREATE TABLE children (parent_id REFERENCES parents (id))")
            db.exec_driver_sql("INSERT INTO children VALUES (1)")

        monkeypatch.setattr("app.main.engine", legacy_engine)
        with pytest.raises(RuntimeError, match="foreign key violation.*children.*parents"):
            with TestClient(app):
                pytest.fail("The application started with orphaned records.")

        with legacy_engine.connect() as db:
            assert db.exec_driver_sql("SELECT COUNT(*) FROM children").scalar() == 1
    finally:
        legacy_engine.dispose()
