import re
from datetime import date as date_value
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
    model_validator,
)

from app.schemas.budgets import BudgetYear
from app.schemas.transactions import TransactionRead

_MONEY_PATTERN = r"^-?(?:0|[1-9][0-9]{0,9})\.[0-9]{2}$"
_DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_NO_NULL = r"^[^\x00]*$"
MoneyText = Annotated[str, Field(pattern=_MONEY_PATTERN)]
DateText = Annotated[str, Field(pattern=_DATE_PATTERN)]


def _parse_money(value: object) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(_MONEY_PATTERN, value) or value == "-0.00":
        raise ValueError("Use a decimal string with exactly two decimals")
    return Decimal(value)


def _parse_date(value: object) -> date_value:
    if not isinstance(value, str) or not re.fullmatch(_DATE_PATTERN, value):
        raise ValueError("Use YYYY-MM-DD")
    parsed = date_value.fromisoformat(value)
    if not 1900 <= parsed.year <= 2100:
        raise ValueError("Date must be between 1900 and 2100")
    return parsed


Money = Annotated[Decimal, BeforeValidator(_parse_money, json_schema_input_type=MoneyText)]
BankDate = Annotated[date_value, BeforeValidator(_parse_date, json_schema_input_type=DateText)]
LineRef = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=_NO_NULL)
]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512, pattern=_NO_NULL)
]


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BatchSource(BatchInput):
    label: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=_NO_NULL),
    ]
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")


class Statement(BatchInput):
    account_id: UUID
    date_from: BankDate = Field(alias="from")
    date_to: BankDate = Field(alias="to")
    opening_balance: Money
    closing_balance: Money
    create_opening_balance: bool = False


class BankLine(BatchInput):
    ref: LineRef
    date: BankDate
    amount: Money
    description: str = Field(min_length=1, max_length=512, pattern=_NO_NULL)
    bank_id: str | None = Field(default=None, min_length=1, max_length=255, pattern=_NO_NULL)


class IgnoredLine(BatchInput):
    ref: LineRef
    reason: Description


class Adjustment(BatchInput):
    amount: Money
    reason: Description


class NewMovement(BatchInput):
    action: Literal["check", "create"]
    date: BankDate
    amount: Money
    description: Description
    line_refs: list[LineRef] = Field(default_factory=list, max_length=500)
    category_id: UUID | None = None
    transfer_account_id: UUID | None = None
    transfer_transaction_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=4000, pattern=_NO_NULL)
    adjustment: Adjustment | None = None
    # Keep batches recorded before Payflow support comparable with their original hashes.
    payflow_role: Literal["expense", "settlement"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    payflow_gross_amount: Money | None = Field(default=None, exclude_if=lambda value: value is None)
    payflow_full_net_amount: Money | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_payflow_transfer(self) -> "NewMovement":
        if (self.transfer_account_id is not None or self.transfer_transaction_id is not None) and (
            self.payflow_role is not None
            or self.payflow_gross_amount is not None
            or self.payflow_full_net_amount is not None
        ):
            raise ValueError("A Payflow movement cannot also be a transfer")
        return self


class LinkMovement(BatchInput):
    action: Literal["link"]
    transaction_id: UUID
    amount: Money
    line_refs: list[LineRef] = Field(min_length=1, max_length=500)


class AttachMovement(BatchInput):
    action: Literal["attach"]
    transaction_id: UUID
    amount: Money
    line_refs: list[LineRef] = Field(default_factory=list, max_length=500)
    adjustment: Adjustment | None = None
    previous_amount: Money | None = Field(default=None, exclude_if=lambda value: value is None)


Movement = Annotated[NewMovement | LinkMovement | AttachMovement, Field(discriminator="action")]


class BudgetUpsert(BatchInput):
    year: BudgetYear = Field(default_factory=lambda: 2026)
    category_id: UUID
    period_type: Literal["monthly", "annual"] = "monthly"
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: Annotated[Money, Field(gt=0)]

    @model_serializer(mode="wrap", when_used="json")
    def serialize_budget(self, handler: SerializerFunctionWrapHandler):
        # Preserve the original batch digest only for rows sent without a year.
        data = handler(self)
        if "year" not in self.model_fields_set:
            data.pop("year", None)
        return data


class AgentBatchRequest(BatchInput):
    id: UUID
    dry_run: bool = True
    source: BatchSource | None = None
    account_id: UUID | None = None
    statement: Statement | None = None
    bank_lines: list[BankLine] = Field(default_factory=list, max_length=500)
    transactions: list[Movement] = Field(default_factory=list, max_length=500)
    ignored_lines: list[IgnoredLine] = Field(default_factory=list, max_length=500)
    budgets: list[BudgetUpsert] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def validate_batch_size(self) -> "AgentBatchRequest":
        manual_count = sum(not movement.line_refs for movement in self.transactions)
        size = len(self.bank_lines) + manual_count + len(self.budgets)
        if size > 500:
            raise ValueError(
                "A batch can contain at most 500 bank lines, manual movements and budgets"
            )
        if not (size or self.statement or self.transactions or self.ignored_lines):
            raise ValueError("Provide a statement, bank lines, movements or budgets")
        return self


class Reconciliation(BaseModel):
    opening_balance: Decimal
    closing_balance: Decimal
    bank_line_total: Decimal
    app_open_before: Decimal
    app_open_after: Decimal
    app_close_before: Decimal
    app_close_after: Decimal
    opening_gap_before: Decimal
    opening_gap_after: Decimal
    closing_gap_before: Decimal
    closing_gap_after: Decimal


LineStatus = Literal["created", "linked", "attached", "ignored", "known"]


class LineResult(BaseModel):
    ref: str
    status: LineStatus
    transaction_id: UUID | None = None
    reason: str | None = None


class AdjustmentResult(BaseModel):
    transaction_id: UUID
    amount: Decimal
    effect: Decimal
    reason: str | None = None


class BudgetResult(BaseModel):
    # Summaries stored before the migration refer to the original 2026 row.
    year: BudgetYear = 2026
    id: UUID
    category_id: UUID
    period_type: Literal["monthly", "annual"]
    previous_amount: Decimal | None
    previous_currency: str | None
    amount: Decimal
    currency: str


class BatchSummary(BaseModel):
    account_id: UUID | None = None
    currency: str | None = None
    bank_lines: list[LineResult] = Field(default_factory=list)
    created_movements: int = 0
    created_transfer_legs: int = 0
    linked_movements: int = 0
    attached_movements: int = 0
    uncategorized_movements: int = 0
    income: Decimal = Decimal("0.00")
    expenses: Decimal = Decimal("0.00")
    adjustment_effect: Decimal = Decimal("0.00")
    adjustments: list[AdjustmentResult] = Field(default_factory=list)
    payflow_movements: list[TransactionRead] = Field(default_factory=list)
    budgets: list[BudgetResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    reconciliation: Reconciliation | None = None


class AgentBatchResponse(BaseModel):
    id: UUID
    state: Literal["dry_run", "committed", "undone"]
    source: BatchSource | None = None
    created_at: datetime | None = None
    undone_at: datetime | None = None
    summary: BatchSummary


class UndoBatchRequest(BatchInput):
    dry_run: bool = True
    force: bool = False


class UndoBatchResponse(BaseModel):
    id: UUID
    state: Literal["dry_run", "undone"]
    removed_bank_lines: int
    removed_movements: int
    restored_movements: int
    removed_budgets: int
    restored_budgets: int
