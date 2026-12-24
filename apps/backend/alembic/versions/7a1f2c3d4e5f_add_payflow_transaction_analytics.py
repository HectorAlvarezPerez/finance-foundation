"""Add Payflow transaction analytics columns.

Revision ID: 7a1f2c3d4e5f
Revises: f6b7c8d90123
"""

import sqlalchemy as sa

from alembic import op

revision = "7a1f2c3d4e5f"
down_revision = "f6b7c8d90123"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("transactions") as batch_op:
        batch_op.add_column(sa.Column("payflow_role", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("payflow_gross_amount", sa.Numeric(12, 2), nullable=True))
        batch_op.add_column(sa.Column("payflow_full_net_amount", sa.Numeric(12, 2), nullable=True))
        batch_op.create_check_constraint(
            "ck_transactions_payflow_state",
            "(payflow_role IS NULL AND payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL) OR (payflow_role = 'expense' AND amount < 0 AND payflow_gross_amount IS NOT NULL AND payflow_gross_amount >= 0 AND payflow_full_net_amount IS NOT NULL AND payflow_full_net_amount >= 0 AND payflow_gross_amount >= payflow_full_net_amount AND payflow_full_net_amount >= -amount) OR (payflow_role = 'settlement' AND amount >= 0 AND payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL)",
        )


def downgrade() -> None:
    with op.batch_alter_table("transactions") as batch_op:
        batch_op.drop_constraint("ck_transactions_payflow_state", type_="check")
        batch_op.drop_column("payflow_full_net_amount")
        batch_op.drop_column("payflow_gross_amount")
        batch_op.drop_column("payflow_role")
