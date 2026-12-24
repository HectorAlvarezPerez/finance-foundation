"""Integration tests against an empty, disposable PostgreSQL database."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from alembic import command
from app.core.agent_tokens import generate_agent_token, hash_agent_token
from app.core.config import settings
from app.core.security import hash_password
from app.db.session import get_db
from app.main import app
from app.models.account import Account
from app.models.agent import AgentBankLine, AgentBatch, AgentToken
from app.models.transaction import Transaction
from app.models.user import User
from app.repositories.transaction_repository import TransactionRepository

PAYFLOW = "7a1f2c3d4e5f"


@pytest.fixture
def postgres_engine(monkeypatch):
    url = os.environ.get("FINANCE_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set FINANCE_TEST_POSTGRES_URL to a fresh disposable PostgreSQL database")
    target = sa.make_url(url)
    assert target.get_backend_name() == "postgresql"
    assert target.host in {"localhost", "127.0.0.1"}
    assert target.database and target.database.startswith("ff_test_")
    admin = sa.create_engine(target, isolation_level="AUTOCOMMIT", hide_parameters=True)
    assert not sa.inspect(admin).get_table_names(), "Use a fresh disposable database"
    name = f"ff_test_{uuid4().hex}"
    with admin.connect() as conn:
        conn.exec_driver_sql(f"CREATE DATABASE {name}")
    database = target.set(database=name)
    engine = sa.create_engine(database, hide_parameters=True)
    monkeypatch.setattr(settings, "database_url", database.render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {name}")
        admin.dispose()


@contextmanager
def postgres_client(engine):
    def get_test_db():
        with Session(engine, autoflush=False) as db:
            yield db

    old = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = get_test_db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides[get_db] = old


def test_should_keep_payflow_rows_and_login_when_upgrading_a_running_postgres_database(
    postgres_engine,
):
    config = Config("alembic.ini")
    command.upgrade(config, PAYFLOW)
    metadata = sa.MetaData()
    metadata.reflect(
        postgres_engine, only=["users", "accounts", "transactions", "user_credentials"]
    )
    users, accounts, transactions, credentials = (
        metadata.tables[name] for name in ("users", "accounts", "transactions", "user_credentials")
    )
    owner, account = uuid4(), uuid4()
    password = "Synthetic passphrase 39"
    with postgres_engine.begin() as conn:
        conn.execute(
            users.insert().values(
                id=owner,
                name="Synthetic owner",
                email="upgrade@example.com",
                auth_provider_user_id=str(owner),
            )
        )
        conn.execute(
            credentials.insert().values(
                id=uuid4(), user_id=owner, password_hash=hash_password(password)
            )
        )
        conn.execute(
            accounts.insert().values(
                id=account,
                user_id=owner,
                name="Synthetic account",
                type="checking",
                currency="EUR",
            )
        )
        for amount, role, gross, net in [
            (-17, "expense", 29, 21),
            (21, "settlement", None, None),
            (-8, None, None, None),
        ]:
            conn.execute(
                transactions.insert().values(
                    id=uuid4(),
                    user_id=owner,
                    account_id=account,
                    date=date(2025, 6, 12),
                    amount=amount,
                    currency="EUR",
                    description="Synthetic entry",
                    payflow_role=role,
                    payflow_gross_amount=gross,
                    payflow_full_net_amount=net,
                )
            )

    def read_rows_and_totals():
        with postgres_engine.connect() as conn:
            rows = {
                table.name: conn.execute(sa.select(table).order_by(table.c.id)).all()
                for table in metadata.sorted_tables
            }
            totals = conn.execute(
                sa.select(
                    sa.func.count(),
                    sa.func.sum(transactions.c.amount),
                    sa.func.sum(transactions.c.payflow_gross_amount),
                    sa.func.sum(transactions.c.payflow_full_net_amount),
                )
            ).one()
            return rows, totals

    before = read_rows_and_totals()
    assert before[1] == (3, Decimal("-4"), Decimal("29"), Decimal("21"))
    command.upgrade(config, "head")
    assert read_rows_and_totals() == before
    with postgres_engine.connect() as conn:
        assert MigrationContext.configure(conn).get_current_heads() == ("893e654a2e8b",)
    fk = next(
        fk
        for fk in sa.inspect(postgres_engine).get_foreign_keys("transactions")
        if fk["name"] == "fk_transactions_batch_id_agent_batches"
    )
    assert fk["options"] == {"ondelete": "SET NULL"}

    with postgres_client(postgres_engine) as client:
        response = client.post(
            "/api/v1/auth/login", json={"email": "upgrade@example.com", "password": password}
        )
        assert response.status_code == 200, response.text
        assert client.get("/api/v1/auth/me").json()["id"] == str(owner)

    command.downgrade(config, PAYFLOW)
    assert read_rows_and_totals() == before
    command.upgrade(config, "head")
    assert read_rows_and_totals() == before
    command.check(config)


def test_should_page_by_id_when_postgres_rows_share_a_date(postgres_engine):
    command.upgrade(Config("alembic.ini"), "head")
    with Session(postgres_engine) as db:
        user = User(
            name="Pagination test", email="paging@example.com", auth_provider_user_id=str(uuid4())
        )
        db.add(user)
        db.flush()
        account = Account(
            user_id=user.id, name="Synthetic account", type="checking", currency="EUR"
        )
        db.add(account)
        db.flush()
        ids = [uuid4() for _ in range(121)]
        for row_id in ids:
            db.add(
                Transaction(
                    id=row_id,
                    user_id=user.id,
                    account_id=account.id,
                    date=date(2025, 6, 12),
                    amount=Decimal("-9.00"),
                    currency="EUR",
                    description="Synthetic purchase",
                )
            )
        db.commit()
        repository = TransactionRepository(db)
        observed: list[UUID] = []
        for offset in range(0, len(ids), 17):
            rows, total = repository.list_for_user(user_id=user.id, limit=17, offset=offset)
            assert total == len(ids)
            observed.extend(row.id for row in rows)
        assert observed == sorted(ids)


def test_should_book_only_once_when_the_same_postgres_batch_is_submitted_concurrently(
    postgres_engine,
):
    command.upgrade(Config("alembic.ini"), "head")
    token = generate_agent_token()
    with Session(postgres_engine) as db:
        user = User(
            name="Concurrent writer",
            email="concurrent@example.com",
            auth_provider_user_id=str(uuid4()),
        )
        db.add(user)
        db.flush()
        account = Account(
            user_id=user.id, name="Synthetic account", type="checking", currency="EUR"
        )
        db.add(account)
        db.add(
            AgentToken(
                user_id=user.id,
                name="Synthetic token",
                token_hash=hash_agent_token(token),
                scope="write",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.flush()
        account_id = str(account.id)
        db.commit()

    batch = {
        "id": str(uuid4()),
        "dry_run": False,
        "statement": {
            "account_id": account_id,
            "from": "2025-03-01",
            "to": "2025-03-31",
            "opening_balance": "0.00",
            "closing_balance": "-4.00",
        },
        "bank_lines": [
            {"ref": "a", "date": "2025-03-14", "amount": "-4.00", "description": "Synthetic debit"}
        ],
        "transactions": [
            {
                "action": "check",
                "line_refs": ["a"],
                "date": "2025-03-14",
                "amount": "-4.00",
                "description": "Synthetic debit",
            }
        ],
    }
    with postgres_client(postgres_engine) as client, ThreadPoolExecutor(max_workers=2) as pool:

        def submit():
            return client.post(
                "/api/v1/agent-batches", headers={"Authorization": f"Bearer {token}"}, json=batch
            )

        one, two = pool.submit(submit), pool.submit(submit)
        first, second = one.result(), two.result()
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()

    with Session(postgres_engine) as db:
        for table in (Transaction, AgentBankLine, AgentBatch):
            assert db.scalar(sa.select(sa.func.count()).select_from(table)) == 1
