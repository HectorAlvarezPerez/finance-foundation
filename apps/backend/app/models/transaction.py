from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Date, ForeignKey, Numeric, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.account import Account
    from app.models.category import Category
    from app.models.user import User


class Transaction(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint(
            "(payflow_role IS NOT NULL OR "
            "(payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL)) AND "
            "((payflow_role IS NULL AND payflow_gross_amount IS NULL "
            "AND payflow_full_net_amount IS NULL) OR "
            "(payflow_role = 'expense' AND amount < 0 "
            "AND payflow_gross_amount IS NOT NULL AND payflow_gross_amount >= 0 "
            "AND payflow_full_net_amount IS NOT NULL AND payflow_full_net_amount >= 0 "
            "AND payflow_gross_amount >= payflow_full_net_amount "
            "AND payflow_full_net_amount >= -amount) OR "
            "(payflow_role = 'settlement' AND amount >= 0 "
            "AND payflow_gross_amount IS NULL AND payflow_full_net_amount IS NULL))",
            name="payflow_state",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    description: Mapped[str] = mapped_column(String(512), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Two transactions sharing a transfer_group_id are the debit/credit legs of a
    # transfer between the user's own accounts.
    transfer_group_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    payflow_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payflow_gross_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    payflow_full_net_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)

    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_batches.id", ondelete="SET NULL"), index=True
    )

    user: Mapped["User"] = relationship(back_populates="transactions")
    account: Mapped["Account"] = relationship(back_populates="transactions")
    category: Mapped["Category | None"] = relationship(back_populates="transactions")

    @property
    def payflow_savings_amount(self) -> Decimal | None:
        if self.payflow_role != "expense":
            return None
        if self.payflow_gross_amount is None or self.payflow_full_net_amount is None:
            return None
        return (self.payflow_gross_amount - self.payflow_full_net_amount).quantize(Decimal("0.01"))

    @property
    def payflow_reimbursement_amount(self) -> Decimal | None:
        if self.payflow_role != "expense" or self.payflow_full_net_amount is None:
            return None
        return (self.payflow_full_net_amount - abs(self.amount)).quantize(Decimal("0.01"))
