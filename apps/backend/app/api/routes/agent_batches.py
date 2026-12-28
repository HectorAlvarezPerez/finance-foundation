import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError

from app.api.agent_auth import AgentReader, AgentWriter
from app.api.deps import DBSession
from app.schemas.agent_batches import (
    AgentBatchRequest,
    AgentBatchResponse,
    UndoBatchRequest,
    UndoBatchResponse,
)
from app.services.agent_batch_service import apply_batch, read_batch
from app.services.agent_batch_undo import undo_batch

logger = logging.getLogger(__name__)

# These locations come from the contract. Unknown keys in invalid payloads can
# themselves contain sensitive data, just like Pydantic's input and ctx fields.
_PUBLIC_FIELDS = {
    "body",
    "path",
    "batch_id",
    "id",
    "dry_run",
    "force",
    "source",
    "label",
    "sha256",
    "statement",
    "account_id",
    "from",
    "to",
    "opening_balance",
    "closing_balance",
    "create_opening_balance",
    "bank_lines",
    "ref",
    "date",
    "amount",
    "previous_amount",
    "payflow_role",
    "payflow_gross_amount",
    "payflow_full_net_amount",
    "description",
    "bank_id",
    "transactions",
    "check",
    "create",
    "link",
    "attach",
    "action",
    "transaction_id",
    "line_refs",
    "category_id",
    "transfer_account_id",
    "transfer_transaction_id",
    "notes",
    "adjustment",
    "reason",
    "ignored_lines",
    "budgets",
    "period_type",
    "year",
    "currency",
}


class AgentBatchRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                safe_errors = [
                    {
                        "loc": [
                            part if isinstance(part, int) or part in _PUBLIC_FIELDS else "field"
                            for part in error["loc"]
                        ],
                        "msg": "Invalid batch value",
                        "type": error["type"],
                    }
                    for error in exc.errors()
                ]
                raise HTTPException(422, safe_errors) from None
            except ResponseValidationError:
                raise HTTPException(500, "Invalid batch response") from None
            except IntegrityError:
                raise HTTPException(409, "Batch conflicts with an existing record") from None
            except SQLAlchemyError as exc:
                original = exc.orig if isinstance(exc, DBAPIError) else exc
                logger.warning(
                    "Agent batch database failure class=%s sqlstate=%s",
                    type(original).__name__,
                    getattr(original, "sqlstate", None),
                )
                raise HTTPException(503, "Batch database operation failed") from None

        return handle


router = APIRouter(prefix="/agent-batches", tags=["agent-batches"], route_class=AgentBatchRoute)


@router.post("", response_model=AgentBatchResponse)
def post_batch(payload: AgentBatchRequest, actor: AgentWriter, db: DBSession) -> AgentBatchResponse:
    return apply_batch(db, actor, payload)


@router.get("/{batch_id}", response_model=AgentBatchResponse)
def get_batch(batch_id: UUID, actor: AgentReader, db: DBSession) -> AgentBatchResponse:
    return read_batch(db, actor, batch_id)


@router.post("/{batch_id}/undo", response_model=UndoBatchResponse)
def post_batch_undo(
    batch_id: UUID, payload: UndoBatchRequest, actor: AgentWriter, db: DBSession
) -> UndoBatchResponse:
    return undo_batch(db, actor, batch_id, payload)
