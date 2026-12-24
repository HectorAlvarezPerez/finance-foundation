"""Add agent credentials, batches and bank lines.

Revision ID: 893e654a2e8b
Revises: 6c18a8dae194
"""

import sqlalchemy as sa

from alembic import op

revision = "893e654a2e8b"
down_revision = "6c18a8dae194"
branch_labels = None
depends_on = None

_CHECK_NAME = "ck_transactions_payflow_state"
_LEGACY_PAYFLOW_CHECK = (
    "(payflow_role IS NULL AND payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL) "
    "OR (payflow_role = 'expense' AND amount < 0 AND payflow_gross_amount IS NOT NULL AND "
    "payflow_gross_amount >= 0 AND payflow_full_net_amount IS NOT NULL AND "
    "payflow_full_net_amount >= 0 AND payflow_gross_amount >= payflow_full_net_amount AND "
    "payflow_full_net_amount >= -amount) OR (payflow_role = 'settlement' AND amount >= 0 AND "
    "payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL)"
)
_NO_UNTAGGED_ANALYTICS = (
    "payflow_role IS NOT NULL OR (payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL)"
)


def _existing_payflow_check_name() -> str:
    # PostgreSQL below 893e654a2e8b may have applied the naming convention
    # to the name already supplied by the Payflow revision.
    generated_name = f"ck_transactions_{_CHECK_NAME}"
    if op.get_context().as_sql:
        return generated_name if op.get_context().dialect.name == "postgresql" else _CHECK_NAME
    names = {
        item["name"] for item in sa.inspect(op.get_bind()).get_check_constraints("transactions")
    }
    candidates = names & {_CHECK_NAME, generated_name}
    if len(candidates) != 1:
        raise RuntimeError("Expected exactly one Payflow check constraint on transactions")
    return next(iter(candidates))


def upgrade() -> None:
    if not op.get_context().as_sql and op.get_bind().scalar(
        sa.text(f"SELECT 1 FROM transactions WHERE NOT ({_NO_UNTAGGED_ANALYTICS}) LIMIT 1")
    ):
        raise RuntimeError("Payflow amounts without a role must be reviewed before upgrading")

    check_name = _existing_payflow_check_name()
    op.create_table(
        "agent_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("scope", sa.String(5), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("scope IN ('read', 'write')", name="ck_agent_tokens_scope"),
        sa.UniqueConstraint("token_hash", name="uq_agent_tokens_token_hash"),
    )
    op.create_index("ix_agent_tokens_user_id", "agent_tokens", ["user_id"])
    op.create_table(
        "agent_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "token_id",
            sa.Uuid(),
            sa.ForeignKey("agent_tokens.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("source", sa.JSON()),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("undone_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_agent_batches_token_id", "agent_batches", ["token_id"])
    with op.batch_alter_table("transactions") as batch:
        batch.add_column(sa.Column("batch_id", sa.Uuid()))
        batch.create_foreign_key(
            "fk_transactions_batch_id_agent_batches",
            "agent_batches",
            ["batch_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.drop_constraint(op.f(check_name), type_="check")
        batch.create_check_constraint(
            op.f(check_name), f"({_NO_UNTAGGED_ANALYTICS}) AND ({_LEGACY_PAYFLOW_CHECK})"
        )
    op.create_index("ix_transactions_batch_id", "transactions", ["batch_id"])
    op.create_table(
        "agent_bank_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "batch_id",
            sa.Uuid(),
            sa.ForeignKey("agent_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "transaction_id", sa.Uuid(), sa.ForeignKey("transactions.id", ondelete="SET NULL")
        ),
        sa.Column("external_id", sa.String(260), nullable=False),
        sa.Column("bank_id", sa.String(255)),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("description", sa.String(512), nullable=False),
        sa.Column("ignored_reason", sa.String(512)),
        sa.UniqueConstraint("account_id", "external_id", name="uq_agent_bank_lines_account_id"),
    )
    op.create_index("ix_agent_bank_lines_batch_id", "agent_bank_lines", ["batch_id"])
    op.create_index("ix_agent_bank_lines_transaction_id", "agent_bank_lines", ["transaction_id"])


def downgrade() -> None:
    check_name = _existing_payflow_check_name()
    op.drop_table("agent_bank_lines")
    with op.batch_alter_table("transactions") as batch:
        batch.drop_index("ix_transactions_batch_id")
        batch.drop_constraint("fk_transactions_batch_id_agent_batches", type_="foreignkey")
        batch.drop_column("batch_id")
        batch.drop_constraint(op.f(check_name), type_="check")
        batch.create_check_constraint(op.f(check_name), _LEGACY_PAYFLOW_CHECK)
    op.drop_table("agent_batches")
    op.drop_table("agent_tokens")
