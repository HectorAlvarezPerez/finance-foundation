from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.core.config import settings

PAYFLOW = "7a1f2c3d4e5f"
PREVIOUS = "f6b7c8d90123"


def test_should_preserve_rows_and_reject_untagged_amounts_when_upgrading_payflow(
    tmp_path, monkeypatch
) -> None:
    url = f"sqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setattr(settings, "database_url", url)
    config = Config("alembic.ini")
    command.upgrade(config, PREVIOUS)

    engine = sa.create_engine(url)
    metadata = sa.MetaData()
    users = sa.Table("users", metadata, autoload_with=engine)
    accounts = sa.Table("accounts", metadata, autoload_with=engine)
    transactions = sa.Table("transactions", metadata, autoload_with=engine)
    user_id, account_id, transaction_id = uuid4().hex, uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            users.insert().values(
                id=user_id,
                name="Test Owner",
                email="owner@example.com",
                auth_provider_user_id=user_id,
            )
        )
        conn.execute(
            accounts.insert().values(
                id=account_id,
                user_id=user_id,
                name="Test Account",
                type="checking",
                currency="EUR",
            )
        )
        conn.execute(
            transactions.insert().values(
                id=transaction_id,
                user_id=user_id,
                account_id=account_id,
                date=date(2025, 1, 2),
                amount=Decimal("-13.00"),
                currency="EUR",
                description="Test debit",
            )
        )

    command.upgrade(config, PAYFLOW)
    upgraded = sa.Table("transactions", sa.MetaData(), autoload_with=engine)
    assert {ck["name"] for ck in sa.inspect(engine).get_check_constraints("transactions")} >= {
        "ck_transactions_payflow_state"
    }
    with engine.connect() as conn:
        row = conn.execute(sa.select(upgraded)).one()
        assert row.id == transaction_id
        assert row.amount == Decimal("-13.00")
        assert (row.payflow_role, row.payflow_gross_amount, row.payflow_full_net_amount) == (
            None,
            None,
            None,
        )
        with pytest.raises(IntegrityError):
            conn.execute(
                upgraded.update().values(
                    payflow_role="expense",
                    payflow_gross_amount=23,
                    payflow_full_net_amount=12,
                )
            )

    untagged_amounts = upgraded.update().values(
        payflow_role=None, payflow_gross_amount=25, payflow_full_net_amount=20
    )
    command.upgrade(config, "head")
    with (
        pytest.raises(IntegrityError, match="ck_transactions_payflow_state"),
        engine.begin() as conn,
    ):
        conn.execute(untagged_amounts)
    command.check(config)
    command.downgrade(config, PAYFLOW)
    with engine.connect() as conn:
        conn.execute(untagged_amounts)
        conn.rollback()
    command.upgrade(config, "head")
    command.check(config)
    with (
        pytest.raises(IntegrityError, match="ck_transactions_payflow_state"),
        engine.begin() as conn,
    ):
        conn.execute(untagged_amounts)

    command.downgrade(config, PREVIOUS)
    assert "payflow_role" not in {
        col["name"] for col in sa.inspect(engine).get_columns("transactions")
    }
    with engine.connect() as conn:
        assert conn.scalar(sa.select(transactions.c.amount)) == Decimal("-13.00")
    engine.dispose()
