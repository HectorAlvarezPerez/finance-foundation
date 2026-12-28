import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.agent_auth import ReadUserId
from app.api.deps import CurrentUserId, DBSession
from app.models.enums import BudgetPeriodType
from app.repositories.budget_repository import BudgetRepository
from app.repositories.category_repository import CategoryRepository
from app.schemas.budgets import (
    BudgetBatchDeleteRequest,
    BudgetBatchDeleteResponse,
    BudgetCopyRequest,
    BudgetCopyResponse,
    BudgetCreate,
    BudgetListResponse,
    BudgetRead,
    BudgetReorderRequest,
    BudgetSpendResponse,
    BudgetUpdate,
)
from app.services.budget_service import BudgetService

router = APIRouter(prefix="/budgets", tags=["budgets"])


def get_budget_service(db: DBSession) -> BudgetService:
    return BudgetService(BudgetRepository(db), CategoryRepository(db), db)


YearQuery = Annotated[int, Query(ge=2000, le=2100)]
BudgetServiceDep = Annotated[BudgetService, Depends(get_budget_service)]


@router.get("", response_model=BudgetListResponse)
def list_budgets(
    user_id: ReadUserId,
    service: BudgetServiceDep,
    year: YearQuery = 2026,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    period_type: BudgetPeriodType | None = None,
    category_id: uuid.UUID | None = None,
    sort_by: Literal["amount", "created_at", "period_type", "position"] = "position",
    sort_order: Literal["asc", "desc"] = "asc",
) -> BudgetListResponse:
    return service.list_budgets(
        user_id=user_id,
        year=year,
        limit=limit,
        offset=offset,
        period_type=period_type,
        category_id=category_id,
        sort_by=sort_by,
        sort_order=sort_order,
    )


# NOTE: declared before "/{budget_id}" so "spend" is not captured as a budget id.
@router.get("/spend", response_model=BudgetSpendResponse)
def get_budget_spend(
    user_id: ReadUserId,
    service: BudgetServiceDep,
    year: YearQuery,
) -> BudgetSpendResponse:
    return service.get_spend(user_id=user_id, year=year)


@router.post("", response_model=BudgetRead, status_code=status.HTTP_201_CREATED)
def create_budget(
    payload: BudgetCreate,
    user_id: CurrentUserId,
    service: BudgetServiceDep,
) -> BudgetRead:
    budget = service.create_budget(user_id=user_id, payload=payload)
    return BudgetRead.model_validate(budget)


@router.post("/copy-previous")
def copy_previous(
    payload: BudgetCopyRequest, user_id: CurrentUserId, service: BudgetServiceDep
) -> BudgetCopyResponse:
    return service.copy_previous(user_id=user_id, payload=payload)


@router.post("/batch-delete", response_model=BudgetBatchDeleteResponse)
def batch_delete_budgets(
    payload: BudgetBatchDeleteRequest,
    user_id: CurrentUserId,
    service: BudgetServiceDep,
    year: YearQuery = 2026,
) -> BudgetBatchDeleteResponse:
    deleted_count = service.delete_budgets(
        user_id=user_id, year=year, budget_ids=payload.budget_ids
    )
    return BudgetBatchDeleteResponse(deleted_count=deleted_count)


@router.post("/reorder", status_code=status.HTTP_204_NO_CONTENT)
def reorder_budgets(
    payload: BudgetReorderRequest,
    user_id: CurrentUserId,
    service: BudgetServiceDep,
    year: YearQuery = 2026,
) -> Response:
    service.reorder_budgets(user_id=user_id, year=year, budget_ids=payload.budget_ids)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{budget_id}", response_model=BudgetRead)
def get_budget(
    budget_id: uuid.UUID,
    user_id: ReadUserId,
    service: BudgetServiceDep,
    year: YearQuery = 2026,
) -> BudgetRead:
    budget = service.get_budget(user_id=user_id, year=year, budget_id=budget_id)
    return BudgetRead.model_validate(budget)


@router.patch("/{budget_id}", response_model=BudgetRead)
def update_budget(
    budget_id: uuid.UUID,
    payload: BudgetUpdate,
    user_id: CurrentUserId,
    service: BudgetServiceDep,
) -> BudgetRead:
    budget = service.update_budget(user_id=user_id, budget_id=budget_id, payload=payload)
    return BudgetRead.model_validate(budget)


@router.delete("/{budget_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_budget(
    budget_id: uuid.UUID,
    user_id: CurrentUserId,
    service: BudgetServiceDep,
    year: YearQuery = 2026,
) -> Response:
    service.delete_budget(user_id=user_id, year=year, budget_id=budget_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
