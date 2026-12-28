"""Keep recurring budgets as independent historical references through 2026."""

import uuid

import sqlalchemy as sa

from alembic import op

revision = "ab72c194e603"
down_revision = "893e654a2e8b"
branch_labels = None
depends_on = None


def _lock_budgets() -> None:
    bind = op.get_bind()
    # SQLite's legacy driver does not begin a transaction for DDL alone.
    if bind.dialect.name == "sqlite" and not bind.connection.driver_connection.in_transaction:
        bind.exec_driver_sql("BEGIN IMMEDIATE")

    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql("LOCK TABLE budgets IN ACCESS EXCLUSIVE MODE")


def upgrade() -> None:
    _lock_budgets()
    bind = op.get_bind()
    op.add_column("budgets", sa.Column("year", sa.Integer(), nullable=False, server_default="2026"))
    with op.batch_alter_table("budgets") as batch:
        batch.drop_constraint("uq_budgets_user_category_period", type_="unique")
        batch.alter_column("year", existing_type=sa.Integer(), server_default=None)
        batch.create_check_constraint(op.f("ck_budgets_year_range"), "year BETWEEN 2000 AND 2100")
        batch.create_unique_constraint(
            "uq_budgets_user_year_category_period",
            ["user_id", "year", "category_id", "period_type"],
        )

    budgets = sa.Table("budgets", sa.MetaData(), autoload_with=bind)
    originals = bind.execute(sa.select(budgets).where(budgets.c.year == 2026)).mappings().all()
    for row in originals:
        bind.execute(
            budgets.insert(),
            [
                {
                    **row,
                    "id": uuid.uuid4() if isinstance(row["id"], uuid.UUID) else uuid.uuid4().hex,
                    "year": year,
                }
                for year in range(2000, 2026)
            ],
        )


def downgrade() -> None:
    _lock_budgets()
    if op.get_bind().scalar(sa.text("SELECT 1 FROM budgets LIMIT 1")):
        raise RuntimeError(
            "Recurring budgets cannot represent independent years. Restore a backup."
        )
    with op.batch_alter_table("budgets") as batch:
        batch.drop_constraint("uq_budgets_user_year_category_period", type_="unique")
        batch.drop_constraint(op.f("ck_budgets_year_range"), type_="check")
        batch.drop_column("year")
        batch.create_unique_constraint(
            "uq_budgets_user_category_period", ["user_id", "category_id", "period_type"]
        )
