import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class InsightsTopCategoryRead(BaseModel):
    category_id: uuid.UUID | None
    name: str
    color: str
    total: Decimal


class InsightsCategoryTotalRead(BaseModel):
    category_id: uuid.UUID | None
    name: str
    color: str
    type: Literal["income", "expense", "transfer"]
    total: Decimal


class InsightsDailyPacingRead(BaseModel):
    day: int
    current_month_cumulative: Decimal | None = None
    previous_month_cumulative: Decimal | None = None


class NetWorthPointRead(BaseModel):
    month_key: str
    month_label: str
    value: Decimal


class NetWorthRead(BaseModel):
    currency: str | None
    accounts_value: Decimal
    investments_value: Decimal
    net_worth: Decimal
    history: list[NetWorthPointRead]


class SubscriptionRead(BaseModel):
    label: str
    category_id: uuid.UUID | None
    category_name: str | None
    currency: str
    monthly_estimate: Decimal
    occurrences: int
    last_date: date


class SubscriptionsRead(BaseModel):
    currency: str | None
    total_monthly_estimate: Decimal
    items: list[SubscriptionRead]


class InsightsMonthlyBucketRead(BaseModel):
    month_key: str
    month_label: str
    income: Decimal
    expenses: Decimal
    net: Decimal
    transactions: int


class InsightsAccountBalanceRead(BaseModel):
    account_id: uuid.UUID
    name: str
    currency: str
    total: Decimal


class PayflowMonthlyInsightRead(BaseModel):
    gross_consumption: Decimal
    full_net_cost: Decimal
    savings: Decimal
    savings_rate: Decimal | None
    reimbursement: Decimal


class InsightsMonthRead(BaseModel):
    month_key: str = Field(pattern=r"^\d{4}-\d{2}$")
    month_label: str


class InsightsSummaryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    income: Decimal
    expenses: Decimal
    balance: Decimal
    transaction_count: int
    top_categories: list[InsightsTopCategoryRead]
    monthly_comparison: list[InsightsMonthlyBucketRead]
    account_balances: list[InsightsAccountBalanceRead]
    available_months: list[InsightsMonthRead] = Field(default_factory=list)
    expense_categories: list[InsightsCategoryTotalRead] = Field(default_factory=list)
    daily_pacing: list[InsightsDailyPacingRead] = Field(default_factory=list)
    savings_rate: float = 0.0
    payflow: PayflowMonthlyInsightRead | None = None
