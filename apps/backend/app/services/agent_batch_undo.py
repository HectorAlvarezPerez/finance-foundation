from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.agent_auth import AgentActor
from app.models.agent import AgentBankLine, AgentBatch, AgentToken
from app.models.budget import Budget
from app.models.transaction import Transaction
from app.schemas.agent_batches import UndoBatchRequest, UndoBatchResponse
from app.services.agent_batch_service import (
    Change,
    find_batch,
    lock_agent_writer,
    require_mutable_movement,
    snapshot,
)


def undo_batch(
    db: Session, actor: AgentActor, batch_id: UUID, payload: UndoBatchRequest
) -> UndoBatchResponse:
    lock_agent_writer(db, actor.user_id)
    batch = find_batch(db, actor.user_id, batch_id)
    if batch.token_id != actor.token_id:
        raise HTTPException(403, "Only the token that created a batch can undo it")
    if batch.undone_at is not None:
        result = UndoBatchResponse.model_validate(batch.changes["undo_result"])
        db.rollback()
        return result

    changes: list[Change] = batch.changes["rows"]
    _require_no_dependent_batches(db, actor.user_id, batch, changes)
    checked = []
    conflicts = []
    for change in changes:
        table = Transaction if change["kind"] == "transaction" else Budget
        after = change["after"]
        row = db.scalar(
            select(table)
            .where(
                table.id == UUID(after["id"]),
                table.user_id == actor.user_id,
            )
            .with_for_update()
        )
        if row is None or snapshot(row) != after:
            conflicts.append({"kind": change["kind"], "id": after["id"]})
        if row is not None:
            if isinstance(row, Transaction) and change.get("action") != "link":
                require_mutable_movement(row)
            checked.append((change, row))

    line_count = (
        db.scalar(
            select(func.count())
            .select_from(AgentBankLine)
            .where(AgentBankLine.batch_id == batch_id)
        )
        or 0
    )
    if line_count != batch.changes["bank_line_count"]:
        conflicts.append({"kind": "bank_lines", "id": str(batch_id)})
    if conflicts and not payload.force:
        raise HTTPException(409, {"code": "undo_conflict", "items": conflicts})

    db.execute(delete(AgentBankLine).where(AgentBankLine.batch_id == batch.id))
    result = UndoBatchResponse(
        id=batch_id,
        state="dry_run" if payload.dry_run else "undone",
        removed_bank_lines=line_count,
        removed_movements=0,
        restored_movements=0,
        removed_budgets=0,
        restored_budgets=0,
    )
    for change, row in reversed(checked):
        before = change["before"]
        if before is None:
            db.delete(row)
            if isinstance(row, Transaction):
                result.removed_movements += 1
            else:
                result.removed_budgets += 1
        elif change.get("action") != "link":
            row.amount = Decimal(before["amount"])
            if isinstance(row, Budget):
                row.currency = before["currency"]
                result.restored_budgets += 1
            else:
                result.restored_movements += 1
            # Restore the previous version so earlier batches can also be undone in order.
            row.updated_at = datetime.fromisoformat(before["updated_at"])
    db.flush()

    if payload.dry_run:
        db.rollback()
    else:
        batch.undone_at = datetime.now(UTC)
        batch.changes = {**batch.changes, "undo_result": result.model_dump(mode="json")}
        db.commit()
    return result


def _require_no_dependent_batches(
    db: Session, user_id: UUID, batch: AgentBatch, changes: list[Change]
) -> None:
    targets = {(change["kind"], change["after"]["id"]) for change in changes}
    if not targets:
        return
    newer_batches = db.scalars(
        select(AgentBatch)
        .join(AgentToken, AgentBatch.token_id == AgentToken.id)
        .where(
            AgentToken.user_id == user_id,
            AgentBatch.created_at > batch.created_at,
            AgentBatch.undone_at.is_(None),
        )
    )
    dependents = [
        str(newer.id)
        for newer in newer_batches
        if any((row["kind"], row["after"]["id"]) in targets for row in newer.changes["rows"])
    ]
    if dependents:
        raise HTTPException(409, {"code": "dependent_batches", "batch_ids": sorted(dependents)})
