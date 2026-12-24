"""Add the user session version.

Revision ID: 6c18a8dae194
Revises: 7a1f2c3d4e5f
"""

import sqlalchemy as sa

from alembic import op

revision = "6c18a8dae194"
down_revision = "7a1f2c3d4e5f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("users", "session_version")
