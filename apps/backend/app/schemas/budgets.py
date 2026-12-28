import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.models.enums import BudgetPeriodType
from app.schemas.common import ORMBaseModel

BudgetYear = Annotated[int, Field(strict=True, ge=2000, le=2100)]


class BudgetBase(BaseModel):
    year: BudgetYear = Field(default_factory=lambda: 2026)
    category_id: uuid.UUID
    period_type: BudgetPeriodType = BudgetPeriodType.MONTHLY
    currency: str = Field(min_length=3, max_length=3)
    amount: Decimal = Field(decimal_places=2, max_digits=12)


class BudgetCreate(BudgetBase):
    pass


class BudgetUpdate(BaseModel):
    year: BudgetYear = Field(default_factory=lambda: 2026)
    category_id: uuid.UUID | None = None
    period_type: BudgetPeriodType | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    amount: Decimal | None = Field(default=None, decimal_places=2, max_digits=12)


class BudgetRead(ORMBaseModel):
    year: BudgetYear
    id: uuid.UUID
    category_id: uuid.UUID
    period_type: BudgetPeriodType
    currency: str
    amount: Decimal
    position: int
    created_at: datetime
    updated_at: datetime


class BudgetListResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    items: list[BudgetRead]
    total: int
    limit: int
    offset: int


class BudgetBatchDeleteRequest(BaseModel):
    budget_ids: list[uuid.UUID] = Field(min_length=1)


class BudgetReorderRequest(BaseModel):
    budget_ids: list[uuid.UUID] = Field(min_length=1)


class BudgetBatchDeleteResponse(BaseModel):
    deleted_count: int


class BudgetSpendItem(BaseModel):
    category_id: uuid.UUID
    month: int = Field(ge=1, le=12)
    spent: Decimal


class BudgetSpendResponse(BaseModel):
    year: int
    items: list[BudgetSpendItem]


class BudgetCopyRequest(BaseModel):
    year: BudgetYear
    dry_run: StrictBool


class BudgetCopyItem(BaseModel):
    category_id: uuid.UUID
    period_type: BudgetPeriodType
    currency: str
    amount: Decimal
    status: Literal["copy", "skip"]


class BudgetCopyResponse(BaseModel):
    year: BudgetYear
    source_year: int
    items: list[BudgetCopyItem]
