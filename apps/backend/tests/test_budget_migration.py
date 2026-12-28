from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from alembic import command
from app.core.config import settings
from app.db.base import Base


def test_recurring_budgets_become_independent_through_2026(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'budget.db'}"
    monkeypatch.setattr(settings, "database_url", url)
    monkeypatch.setattr(Base.metadata, "naming_convention", Base.metadata.naming_convention)
    config = Config("alembic.ini")
    command.upgrade(config, "893e654a2e8b")
    engine = sa.create_engine(url)
    metadata = sa.MetaData()
    users = sa.Table("users", metadata, autoload_with=engine)
    categories = sa.Table("categories", metadata, autoload_with=engine)
    budgets = sa.Table("budgets", metadata, autoload_with=engine)
    owner, category = uuid4().hex, uuid4().hex
    ids = {"monthly": uuid4().hex, "annual": uuid4().hex}
    with engine.begin() as conn:
        conn.execute(
            users.insert().values(
                id=owner, name="A", email="a@example.org", auth_provider_user_id=owner
            )
        )
        conn.execute(
            categories.insert().values(id=category, user_id=owner, name="A", type="expense")
        )
        for period, row_id in ids.items():
            conn.execute(
                budgets.insert().values(
                    id=row_id,
                    user_id=owner,
                    category_id=category,
                    position=3,
                    period_type=period,
                    amount=Decimal("10.55"),
                    currency="GBP",
                )
            )

    command.upgrade(config, "ab72c194e603")
    upgraded = sa.Table("budgets", sa.MetaData(), autoload_with=engine)
    with engine.begin() as conn:
        rows = conn.execute(sa.select(upgraded)).all()
        assert len(rows) == 54
        assert {row.year for row in rows} == set(range(2000, 2027))
        assert {row.period_type: row.id for row in rows if row.year == 2026} == ids
        assert all(
            (row.amount, row.currency, row.position) == (Decimal("10.55"), "GBP", 3) for row in rows
        )
        draft = dict(
            user_id=owner,
            category_id=category,
            period_type="monthly",
            currency="EUR",
            position=1,
            amount=4,
        )
        conn.execute(upgraded.insert().values(**draft, id=uuid4().hex, year=2027))
        for invalid in ({}, {"year": 1999}, {"year": 2101}, {"year": 2027}):
            with pytest.raises(IntegrityError):
                conn.execute(upgraded.insert().values(**draft, **invalid, id=uuid4().hex))
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").first() is None
    with pytest.raises(RuntimeError, match="Restore a backup"):
        command.downgrade(config, "893e654a2e8b")
    with engine.connect() as conn:
        assert conn.scalar(sa.select(sa.func.count()).select_from(upgraded)) == 55
    engine.dispose()


def test_dump_keeps_latest_template_per_year_and_rejects_missing_year():
    from scripts.import_finance_tracker_dump import SelectedUser, build_budget_rows

    owner = uuid4()
    selected = {owner: SelectedUser(owner, "owner@example.org", "synthetic", "Owner")}
    base: dict[str, str | None] = {
        "user_id": str(owner),
        "category_id": str(uuid4()),
        "period_type": "monthly",
        "currency": "EUR",
        "created_at": "2025-01-01",
        "amount": "10.00",
    }
    rows: list[dict[str, str | None]] = [
        {**base, "year": "2026", "amount": "20.00", "updated_at": "2026-03-01"},
        {**base, "year": "2026", "updated_at": "2026-02-01"},
        {**base, "year": "2025"},
        {**base, "year": "2025", "period_type": "annual", "amount": "90.00"},
    ]
    budgets = build_budget_rows(rows, selected_users=selected)
    assert len({b.id for b in budgets}) == 3
    assert {(b.year, b.period_type): b.amount for b in budgets} == {
        (2025, "monthly"): 10,
        (2025, "annual"): 90,
        (2026, "monthly"): 20,
    }
    with pytest.raises(ValueError, match="year"):
        build_budget_rows([*rows, base], selected_users=selected)
